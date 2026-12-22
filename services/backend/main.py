from __future__ import annotations

import hmac
import json
import os
import secrets
import shutil
from contextlib import asynccontextmanager
from datetime import datetime, timezone
from pathlib import Path
from typing import Annotated, Literal
from urllib.parse import quote
from uuid import UUID, uuid4

import httpx
from fastapi import Depends, FastAPI, Form, Header, HTTPException, Request, Response
from fastapi.responses import (
    FileResponse,
    HTMLResponse,
    JSONResponse,
    RedirectResponse,
    StreamingResponse,
)
from fastapi.security import HTTPBasic, HTTPBasicCredentials
from fastapi.staticfiles import StaticFiles
from fastapi.templating import Jinja2Templates
from pydantic import BaseModel, Field, field_validator
from sqlalchemy import desc, func, select, or_
from sqlalchemy.orm import Session, selectinload
from starlette.middleware.sessions import SessionMiddleware

from services.backend.db import (
    EventRecord,
    MediaRecord,
    PetRecord,
    SessionLocal,
    SettingRecord,
    ZoneRecord,
)
from shared.indywatch.config import AppConfig
from shared.indywatch.schemas import Label

APP_CONFIG = AppConfig.load()

DATA_DIR = Path(os.environ.get("INDYWATCH_DATA", "/data")).resolve()
MEDIA_DIR = DATA_DIR / "events"
DELETED_EVENTS_DIR = DATA_DIR / ".deleted-events"
MONITOR_URL = os.environ.get("MONITOR_URL", "http://monitor:8081")
INTERNAL_TOKEN = os.environ.get("INDYWATCH_INTERNAL_TOKEN", "")
SESSION_SECRET = os.environ.get("SESSION_SECRET", "")
security = HTTPBasic(auto_error=False)


@asynccontextmanager
async def lifespan(_app: FastAPI):
    DATA_DIR.mkdir(parents=True, exist_ok=True)
    MEDIA_DIR.mkdir(parents=True, exist_ok=True)
    DELETED_EVENTS_DIR.mkdir(parents=True, exist_ok=True)
    yield


app = FastAPI(title="IndyWatch", version="0.1.0", lifespan=lifespan)
if not SESSION_SECRET:
    raise RuntimeError("SESSION_SECRET is required for dashboard login sessions")
app.add_middleware(
    SessionMiddleware, secret_key=SESSION_SECRET, https_only=os.environ.get("COOKIE_SECURE") == "1"
)
app.mount(
    "/static", StaticFiles(directory="services/backend/static", check_dir=False), name="static"
)
templates = Jinja2Templates(directory="services/backend/templates")


def get_db():
    db = SessionLocal()
    try:
        yield db
    finally:
        db.close()


def credentials_valid(username: str, password: str) -> bool:
    expected_user = os.environ.get("DASHBOARD_USER", "")
    expected_password = os.environ.get("DASHBOARD_PASSWORD", "")
    if not expected_user or not expected_password:
        return False
    # compare_digest on str rejects non-ASCII input with TypeError; compare
    # UTF-8 bytes so unusual credentials fail closed with 401 instead of 500.
    return hmac.compare_digest(
        username.encode("utf-8"), expected_user.encode("utf-8")
    ) and hmac.compare_digest(password.encode("utf-8"), expected_password.encode("utf-8"))


def session_user(request: Request) -> str | None:
    user = request.session.get("user")
    expected_user = os.environ.get("DASHBOARD_USER", "")
    if (
        user
        and expected_user
        and hmac.compare_digest(str(user).encode("utf-8"), expected_user.encode("utf-8"))
    ):
        return str(user)
    return None


def resolve_user(request: Request, credentials: HTTPBasicCredentials | None) -> str | None:
    user = session_user(request)
    if (
        user is None
        and credentials is not None
        and credentials_valid(credentials.username, credentials.password)
    ):
        user = credentials.username
    return user


class LoginRequired(Exception):
    def __init__(self, target: str):
        self.target = target


@app.exception_handler(LoginRequired)
async def redirect_to_login(_request: Request, exc: LoginRequired) -> RedirectResponse:
    return RedirectResponse(f"/login?next={quote(exc.target, safe='')}", status_code=302)


def authenticated(
    request: Request,
    credentials: Annotated[HTTPBasicCredentials | None, Depends(security)],
) -> str:
    user = resolve_user(request, credentials)
    if user is None:
        detail = "Invalid credentials" if credentials is not None else "Authentication required"
        raise HTTPException(status_code=401, detail=detail, headers={"WWW-Authenticate": "Basic"})
    return user


def page_user(request: Request) -> str:
    # Session only: browser-cached HTTP Basic credentials would silently
    # re-authenticate pages right after logout.
    user = session_user(request)
    if user is None:
        target = request.url.path
        if request.url.query:
            target = f"{target}?{request.url.query}"
        raise LoginRequired(target)
    return user


def safe_next(target: str | None) -> str:
    if not target or not target.startswith("/") or target.startswith("//"):
        return "/"
    if "\\" in target or not target.isprintable():
        return "/"
    return target


def require_csrf(request: Request, supplied: str | None) -> None:
    token = request.session.get("csrf")
    if (
        not token
        or not supplied
        or not hmac.compare_digest(str(token).encode("utf-8"), supplied.encode("utf-8"))
    ):
        raise HTTPException(status_code=403, detail="Invalid CSRF token")


def issue_csrf(request: Request) -> str:
    request.session.setdefault("csrf", secrets.token_urlsafe(32))
    return request.session["csrf"]


def deleted_event_marker(event_id: str) -> Path:
    return DELETED_EVENTS_DIR / f"{event_id}.deleted"


@app.get("/health")
def health() -> dict[str, str]:
    return {"status": "ok"}


@app.get("/ready")
def ready(db: Session = Depends(get_db)) -> dict[str, str]:
    try:
        db.execute(select(1))
    except Exception as exc:
        raise HTTPException(503, "database unavailable") from exc
    return {"status": "ready"}


@app.get("/login", response_class=HTMLResponse)
def login_page(request: Request, next: str | None = None):
    if session_user(request):
        return RedirectResponse(safe_next(next), status_code=303)
    return templates.TemplateResponse(
        request=request, name="login.html", context={"next": safe_next(next)}
    )


@app.post("/login")
def login(
    request: Request,
    username: Annotated[str, Form()],
    password: Annotated[str, Form()],
    next: Annotated[str | None, Form()] = None,
):
    if not credentials_valid(username, password):
        return templates.TemplateResponse(
            request=request,
            name="login.html",
            context={"next": safe_next(next), "error": "Invalid username or password."},
            status_code=401,
        )
    request.session["user"] = username
    return RedirectResponse(safe_next(next), status_code=303)


@app.post("/logout")
def logout(request: Request, _user: str = Depends(authenticated)) -> RedirectResponse:
    request.session.clear()
    return RedirectResponse("/login", status_code=303)


@app.get("/metrics", dependencies=[Depends(authenticated)])
def metrics(db: Session = Depends(get_db)) -> Response:
    count = db.query(EventRecord).count()
    body = f"indywatch_events_total {count}\n"
    return Response(content=body, media_type="text/plain; version=0.0.4")


FALSE_POSITIVE_LABELS = (
    Label.FALSE_POSITIVE_PERSON.value,
    Label.FALSE_POSITIVE_ROBOT_VACUUM.value,
    Label.FALSE_POSITIVE_OTHER.value,
)


def filter_false_positives(query, mode: str):
    if mode == "hide":
        return query.where(
            or_(
                EventRecord.reviewed_label.is_(None),
                EventRecord.reviewed_label.not_in(FALSE_POSITIVE_LABELS),
            )
        )
    if mode == "only":
        return query.where(EventRecord.reviewed_label.in_(FALSE_POSITIVE_LABELS))
    return query


def filter_pet(query, pet: str | None):
    """`pet` is a pet id, the literal "none" for unassigned events, or None for all."""
    if pet == "none":
        return query.where(EventRecord.pet_id.is_(None))
    if pet:
        return query.where(EventRecord.pet_id == pet)
    return query


@app.get("/", response_class=HTMLResponse)
def dashboard(
    request: Request,
    page: int = 1,
    false_positives: Literal["all", "hide", "only"] = "all",
    pet: str | None = None,
    _user: str = Depends(page_user),
    db: Session = Depends(get_db),
):
    page_size = 10
    page = max(page, 1)
    query = filter_pet(filter_false_positives(select(EventRecord), false_positives), pet)
    total_events = db.scalar(select(func.count()).select_from(query.subquery())) or 0
    total_pages = max(1, (total_events + page_size - 1) // page_size)
    page = min(page, total_pages)
    # Eager-load media and pet so event_json does not trigger one lazy query per event.
    recent = db.scalars(
        query.options(selectinload(EventRecord.media), selectinload(EventRecord.pet))
        .order_by(desc(EventRecord.started_at), desc(EventRecord.id))
        .offset((page - 1) * page_size)
        .limit(page_size)
    ).all()
    # Registration order: the review form defaults to the first pet added.
    pets = db.scalars(select(PetRecord).order_by(PetRecord.created_at)).all()
    csrf = issue_csrf(request)
    return templates.TemplateResponse(
        request=request,
        name="index.html",
        context={
            "events": recent,
            "csrf": csrf,
            "false_positives": false_positives,
            "pet": pet or "",
            "pets": pets,
            "back_url": f"/?page={page}&false_positives={false_positives}&pet={pet or ''}",
            "page": page,
            "total_pages": total_pages,
            "total_events": total_events,
        },
    )


@app.get("/camera")
def camera_page(request: Request, _user: str = Depends(page_user)):
    return templates.TemplateResponse(
        request=request,
        name="camera.html",
        context={"csrf": issue_csrf(request), "camera": APP_CONFIG.camera},
    )


@app.get("/zones")
def zones_page(request: Request, _user: str = Depends(page_user)):
    return templates.TemplateResponse(
        request=request,
        name="zones.html",
        context={"csrf": issue_csrf(request), "camera": APP_CONFIG.camera},
    )


@app.get("/pets")
def pets_page(request: Request, _user: str = Depends(page_user)):
    return templates.TemplateResponse(
        request=request, name="pets.html", context={"csrf": issue_csrf(request)}
    )


@app.get("/events/{event_id}")
def event_page(
    event_id: UUID,
    request: Request,
    back: str | None = None,
    _user: str = Depends(page_user),
    db: Session = Depends(get_db),
):
    record = db.get(EventRecord, str(event_id))
    if not record:
        raise HTTPException(404, "event not found")
    # Only accept same-site relative paths so "back" cannot be abused as an open redirect.
    back_url = back if back and back.startswith("/") and not back.startswith("//") else None
    # Registration order: the review form defaults to the first pet added.
    pets = db.scalars(select(PetRecord).order_by(PetRecord.created_at)).all()
    return templates.TemplateResponse(
        request=request,
        name="event.html",
        context={
            "event": record,
            "csrf": issue_csrf(request),
            "back_url": back_url,
            "pets": pets,
        },
    )


@app.get("/api/v1/events", dependencies=[Depends(authenticated)])
def list_events(
    limit: int = 50,
    before: str | None = None,
    classification: str | None = None,
    review_status: str | None = None,
    false_positives: Literal["all", "hide", "only"] = "all",
    pet: str | None = None,
    db: Session = Depends(get_db),
):
    limit = min(max(limit, 1), 100)
    query = filter_pet(filter_false_positives(select(EventRecord), false_positives), pet).order_by(
        desc(EventRecord.started_at)
    )
    if before:
        try:
            before_dt = datetime.fromisoformat(before)
        except ValueError as exc:
            raise HTTPException(422, "before must be an ISO-8601 datetime") from exc
        query = query.where(EventRecord.started_at < before_dt)
    if classification:
        query = query.where(
            EventRecord.reviewed_label == classification
            if classification != "unknown"
            else EventRecord.rule_label == "unknown"
        )
    if review_status:
        query = query.where(EventRecord.review_status == review_status)
    records = db.scalars(
        query.options(selectinload(EventRecord.media), selectinload(EventRecord.pet)).limit(limit)
    ).all()
    return [event_json(record) for record in records]


def event_json(record: EventRecord) -> dict[str, object]:
    return {
        "id": record.id,
        "camera_id": record.camera_id,
        "started_at": record.started_at.isoformat(),
        "ended_at": record.ended_at.isoformat() if record.ended_at else None,
        "status": record.status,
        "animal": record.animal,
        "pet_id": record.pet_id,
        "pet_name": record.pet.name if record.pet else None,
        "rule_label": record.rule_label,
        "reviewed_label": record.reviewed_label,
        "review_status": record.review_status,
        "zone_dwell_ms": record.zone_dwell_ms,
        "max_confidence": record.max_confidence,
        "detector_version": record.detector_version,
        "media": [
            {
                "id": media.id,
                "kind": media.kind,
                "captured_at": media.captured_at.isoformat() if media.captured_at else None,
            }
            for media in record.media
        ],
    }


@app.get("/api/v1/events/{event_id}", dependencies=[Depends(authenticated)])
def get_event(event_id: UUID, db: Session = Depends(get_db)):
    record = db.get(EventRecord, str(event_id))
    if not record:
        raise HTTPException(404, "event not found")
    return event_json(record)


class ReviewBody(BaseModel):
    label: Label
    note: str | None = Field(default=None, max_length=2000)
    pet_id: UUID | None = None
    csrf_token: str | None = None


class BulkDeleteBody(BaseModel):
    event_ids: list[UUID] = Field(min_length=1, max_length=10)


def find_event_directory(record: EventRecord) -> Path | None:
    """Find and validate the on-disk directory that owns an event's files."""
    event_id = str(record.id)
    for media in record.media:
        media_path = (DATA_DIR / media.relative_path).resolve()
        if not media_path.is_relative_to(MEDIA_DIR):
            raise HTTPException(409, "event contains a media path outside the events directory")
        current = media_path.parent
        while current != MEDIA_DIR and current.is_relative_to(MEDIA_DIR):
            for name in ("event.json", "active.json"):
                manifest_path = current / name
                if manifest_path.is_file():
                    try:
                        if (
                            json.loads(manifest_path.read_text(encoding="utf-8")).get("id")
                            == event_id
                        ):
                            return current
                    except (OSError, json.JSONDecodeError):
                        continue
            current = current.parent

    # Events without media can still have a manifest and raw evidence directory.
    for name in ("event.json", "active.json"):
        for manifest_path in MEDIA_DIR.rglob(name):
            try:
                if json.loads(manifest_path.read_text(encoding="utf-8")).get("id") == event_id:
                    return manifest_path.parent.resolve()
            except (OSError, json.JSONDecodeError):
                continue
    return None


@app.post("/api/v1/events/bulk-delete")
def bulk_delete_events(
    body: BulkDeleteBody,
    request: Request,
    csrf_header: Annotated[str | None, Header(alias="X-CSRF-Token")] = None,
    _user: str = Depends(authenticated),
    db: Session = Depends(get_db),
):
    require_csrf(request, csrf_header)
    event_ids = list(dict.fromkeys(str(event_id) for event_id in body.event_ids))
    records = [
        record for event_id in event_ids if (record := db.get(EventRecord, event_id)) is not None
    ]
    if any(record.status == "active" for record in records):
        raise HTTPException(409, "active events cannot be deleted")

    directories: list[tuple[Path, Path]] = []
    for record in records:
        event_dir = find_event_directory(record)
        if event_dir is None:
            continue
        active_manifest = event_dir / "active.json"
        if active_manifest.exists():
            raise HTTPException(409, "active events cannot be deleted")
        if not event_dir.is_relative_to(MEDIA_DIR) or event_dir == MEDIA_DIR:
            raise HTTPException(409, "invalid event directory")
        staged_dir = DATA_DIR / f".event-delete-{record.id}"
        directories.append((event_dir, staged_dir))

    staged: list[tuple[Path, Path]] = []
    created_markers: list[Path] = []
    try:
        for record in records:
            marker = deleted_event_marker(record.id)
            try:
                with marker.open("x", encoding="utf-8") as marker_file:
                    marker_file.write("deleted\n")
                created_markers.append(marker)
            except FileExistsError:
                pass
        for event_dir, staged_dir in directories:
            if event_dir.exists():
                if staged_dir.exists():
                    raise HTTPException(409, "event deletion is already in progress")
                event_dir.rename(staged_dir)
                staged.append((event_dir, staged_dir))
        for record in records:
            db.delete(record)
        db.commit()
    except Exception:
        db.rollback()
        for event_dir, staged_dir in reversed(staged):
            if staged_dir.exists() and not event_dir.exists():
                staged_dir.rename(event_dir)
        for marker in created_markers:
            marker.unlink(missing_ok=True)
        raise

    cleanup_pending: list[str] = []
    for _, staged_dir in staged:
        try:
            shutil.rmtree(staged_dir)
        except OSError:
            cleanup_pending.append(staged_dir.name.removeprefix(".event-delete-"))
    return {"deleted": [record.id for record in records], "cleanup_pending": cleanup_pending}


@app.put("/api/v1/events/{event_id}/review")
def review_event(
    event_id: UUID,
    body: ReviewBody,
    request: Request,
    csrf_header: Annotated[str | None, Header(alias="X-CSRF-Token")] = None,
    _user: str = Depends(authenticated),
    db: Session = Depends(get_db),
):
    require_csrf(request, csrf_header or body.csrf_token)
    record = db.get(EventRecord, str(event_id))
    if not record:
        raise HTTPException(404, "event not found")
    if body.pet_id is not None and db.get(PetRecord, str(body.pet_id)) is None:
        raise HTTPException(404, "pet not found")
    record.reviewed_label = body.label.value
    record.review_status = "reviewed"
    record.review_note = body.note
    record.pet_id = str(body.pet_id) if body.pet_id else None
    db.commit()
    return event_json(record)


class PetBody(BaseModel):
    name: str = Field(min_length=1, max_length=80)
    species: str | None = Field(default=None, max_length=40)
    notes: str | None = Field(default=None, max_length=2000)
    csrf_token: str | None = None


def pet_json(pet: PetRecord) -> dict[str, object]:
    return {
        "id": pet.id,
        "name": pet.name,
        "species": pet.species,
        "notes": pet.notes,
        "created_at": pet.created_at.isoformat(),
    }


@app.get("/api/v1/pets", dependencies=[Depends(authenticated)])
def list_pets(db: Session = Depends(get_db)):
    return [pet_json(pet) for pet in db.scalars(select(PetRecord).order_by(PetRecord.name)).all()]


@app.post("/api/v1/pets")
def create_pet(
    body: PetBody,
    request: Request,
    csrf_header: Annotated[str | None, Header(alias="X-CSRF-Token")] = None,
    _user: str = Depends(authenticated),
    db: Session = Depends(get_db),
):
    require_csrf(request, csrf_header or body.csrf_token)
    name = body.name.strip()
    if not name:
        raise HTTPException(422, "pet name must not be empty")
    if db.scalar(select(PetRecord).where(func.lower(PetRecord.name) == name.lower())):
        raise HTTPException(409, "a pet with this name already exists")
    pet = PetRecord(id=str(uuid4()), name=name, species=body.species, notes=body.notes)
    db.add(pet)
    db.commit()
    return pet_json(pet)


@app.put("/api/v1/pets/{pet_id}")
def update_pet(
    pet_id: UUID,
    body: PetBody,
    request: Request,
    csrf_header: Annotated[str | None, Header(alias="X-CSRF-Token")] = None,
    _user: str = Depends(authenticated),
    db: Session = Depends(get_db),
):
    require_csrf(request, csrf_header or body.csrf_token)
    pet = db.get(PetRecord, str(pet_id))
    if not pet:
        raise HTTPException(404, "pet not found")
    name = body.name.strip()
    if not name:
        raise HTTPException(422, "pet name must not be empty")
    existing = db.scalar(
        select(PetRecord).where(func.lower(PetRecord.name) == name.lower(), PetRecord.id != pet.id)
    )
    if existing:
        raise HTTPException(409, "a pet with this name already exists")
    pet.name = name
    pet.species = body.species
    pet.notes = body.notes
    db.commit()
    return pet_json(pet)


@app.delete("/api/v1/pets/{pet_id}")
def delete_pet(
    pet_id: UUID,
    request: Request,
    csrf_header: Annotated[str | None, Header(alias="X-CSRF-Token")] = None,
    _user: str = Depends(authenticated),
    db: Session = Depends(get_db),
):
    require_csrf(request, csrf_header)
    pet = db.get(PetRecord, str(pet_id))
    if not pet:
        raise HTTPException(404, "pet not found")
    db.delete(pet)
    db.commit()
    return {"deleted": True}


def internal_auth(token: Annotated[str | None, Header(alias="X-Internal-Token")] = None) -> None:
    if (
        not INTERNAL_TOKEN
        or not token
        or not hmac.compare_digest(token.encode("utf-8"), INTERNAL_TOKEN.encode("utf-8"))
    ):
        raise HTTPException(401, "internal authentication failed")


class InternalMedia(BaseModel):
    id: UUID
    kind: str
    relative_path: str
    captured_at: datetime | None = None
    duration_ms: int | None = None
    bytes: int = 0


class InternalEvent(BaseModel):
    id: UUID
    camera_id: str = Field(default_factory=lambda: APP_CONFIG.camera.id)
    started_at: datetime
    ended_at: datetime | None = None
    status: str = "complete"
    animal: str | None = None
    rule_label: Label = Label.UNKNOWN
    zone_dwell_ms: int = 0
    max_confidence: float = 0
    detector_version: str = "unknown"
    interruption_reason: str | None = None
    media: list[InternalMedia] = Field(default_factory=list)


@app.post("/internal/events", dependencies=[Depends(internal_auth)])
def upsert_event(body: InternalEvent, db: Session = Depends(get_db)):
    if deleted_event_marker(str(body.id)).exists():
        return {"id": str(body.id), "deleted": True}
    record = db.get(EventRecord, str(body.id))
    if record is None:
        record = EventRecord(
            id=str(body.id),
            started_at=body.started_at,
            review_status="pending",
        )
        db.add(record)
    record.camera_id = body.camera_id
    record.started_at = body.started_at
    record.ended_at = body.ended_at
    record.status = body.status
    record.animal = body.animal
    record.rule_label = body.rule_label.value
    record.zone_dwell_ms = body.zone_dwell_ms
    record.max_confidence = body.max_confidence
    record.detector_version = body.detector_version
    record.interruption_reason = body.interruption_reason
    incoming_ids = {str(item.id) for item in body.media}
    for existing in list(record.media):
        if existing.id not in incoming_ids:
            record.media.remove(existing)
    known = {media.id: media for media in record.media}
    for item in body.media:
        media = known.get(str(item.id))
        if media is None:
            media = MediaRecord(
                id=str(item.id),
                event_id=str(body.id),
                kind=item.kind,
                relative_path=item.relative_path,
            )
            db.add(media)
        media.kind = item.kind
        media.relative_path = item.relative_path
        media.captured_at = item.captured_at
        media.duration_ms = item.duration_ms
        media.bytes = item.bytes
    db.commit()
    return {"id": record.id, "status": record.status}


@app.get("/internal/events/{event_id}", dependencies=[Depends(internal_auth)])
def internal_event(event_id: UUID, db: Session = Depends(get_db)):
    record = db.get(EventRecord, str(event_id))
    if record is None:
        raise HTTPException(404, "event not found")
    return {"id": record.id, "pet_name": record.pet.name if record.pet else None}


@app.delete("/internal/events/{event_id}", dependencies=[Depends(internal_auth)])
def delete_internal_event(event_id: UUID, db: Session = Depends(get_db)):
    record = db.get(EventRecord, str(event_id))
    if record is None:
        deleted_event_marker(str(event_id)).touch(exist_ok=True)
        return {"deleted": False}
    db.delete(record)
    db.commit()
    deleted_event_marker(str(event_id)).touch(exist_ok=True)
    return {"deleted": True}


@app.get("/api/v1/events/{event_id}/media/{media_id}", dependencies=[Depends(authenticated)])
def get_media(event_id: UUID, media_id: UUID, request: Request, db: Session = Depends(get_db)):
    media = db.get(MediaRecord, str(media_id))
    if not media or media.event_id != str(event_id):
        raise HTTPException(404, "media not found")
    resolved = (DATA_DIR / media.relative_path).resolve()
    if not resolved.is_relative_to(DATA_DIR) or not resolved.is_file():
        raise HTTPException(404, "media file not found")
    media_type = {
        ".mp4": "video/mp4",
        ".mkv": "video/x-matroska",
        ".jpg": "image/jpeg",
        ".jpeg": "image/jpeg",
    }.get(resolved.suffix.lower(), "application/octet-stream")
    range_header = request.headers.get("range")
    if range_header and range_header.startswith("bytes="):
        size = resolved.stat().st_size
        start_text, separator, end_text = range_header[6:].partition("-")
        try:
            if not separator or "," in range_header:
                raise ValueError
            if not start_text:
                suffix_size = int(end_text)
                if suffix_size <= 0:
                    raise ValueError
                start = max(0, size - suffix_size)
                end = size - 1
            else:
                start = int(start_text)
                end = min(int(end_text) if end_text else size - 1, size - 1)
            if size == 0 or start < 0 or start > end or start >= size:
                raise ValueError
        except ValueError as exc:
            raise HTTPException(
                416, "invalid range", headers={"Content-Range": f"bytes */{size}"}
            ) from exc

        def chunk():
            with resolved.open("rb") as media_file:
                media_file.seek(start)
                remaining = end - start + 1
                while remaining:
                    data = media_file.read(min(1024 * 1024, remaining))
                    if not data:
                        break
                    remaining -= len(data)
                    yield data

        return StreamingResponse(
            chunk(),
            status_code=206,
            media_type=media_type,
            headers={
                "Accept-Ranges": "bytes",
                "Content-Range": f"bytes {start}-{end}/{resolved.stat().st_size}",
            },
        )
    return FileResponse(resolved, media_type=media_type, headers={"Accept-Ranges": "bytes"})


@app.get("/camera/live", dependencies=[Depends(authenticated)])
async def camera_live():
    async def stream():
        async with httpx.AsyncClient(timeout=None) as client:
            async with client.stream("GET", f"{MONITOR_URL}/preview/live") as response:
                if response.status_code != 200:
                    return
                async for part in response.aiter_bytes():
                    yield part

    return StreamingResponse(stream(), media_type="multipart/x-mixed-replace; boundary=frame")


@app.get("/camera/status", dependencies=[Depends(authenticated)])
async def camera_status():
    try:
        async with httpx.AsyncClient(timeout=2) as client:
            response = await client.get(f"{MONITOR_URL}/status")
            return JSONResponse(response.json(), status_code=response.status_code)
    except httpx.HTTPError:
        return JSONResponse(
            {"connected": False, "stale": True, "error": "monitor unavailable"}, status_code=503
        )


@app.post("/camera/snapshot")
async def camera_snapshot(
    request: Request,
    csrf_token: Annotated[str, Form()],
    _user: str = Depends(authenticated),
):
    require_csrf(request, csrf_token)
    try:
        async with httpx.AsyncClient(timeout=4) as client:
            response = await client.post(
                f"{MONITOR_URL}/snapshot", headers={"X-Internal-Token": INTERNAL_TOKEN}
            )
    except httpx.HTTPError as exc:
        raise HTTPException(503, "camera snapshot unavailable") from exc
    if response.status_code != 200:
        raise HTTPException(response.status_code, response.text)
    return response.json()


@app.get("/api/v1/zones", dependencies=[Depends(authenticated)])
def list_zones(db: Session = Depends(get_db)):
    return [
        {
            "id": zone.id,
            "camera_id": zone.camera_id,
            "name": zone.name,
            "polygon": json.loads(zone.polygon_json),
            "revision": zone.revision,
        }
        for zone in db.scalars(select(ZoneRecord)).all()
    ]


@app.get("/internal/zones", dependencies=[Depends(internal_auth)])
def internal_zones(db: Session = Depends(get_db)):
    return [
        {
            "id": zone.id,
            "camera_id": zone.camera_id,
            "name": zone.name,
            "polygon": json.loads(zone.polygon_json),
            "revision": zone.revision,
        }
        for zone in db.scalars(select(ZoneRecord).order_by(ZoneRecord.name)).all()
    ]


class ZoneBody(BaseModel):
    camera_id: str = Field(default_factory=lambda: APP_CONFIG.camera.id)
    name: str = Field(min_length=1, max_length=80)
    polygon: list[tuple[float, float]] = Field(min_length=3, max_length=64)
    csrf_token: str | None = None

    @field_validator("polygon")
    @classmethod
    def validate_polygon(cls, polygon: list[tuple[float, float]]) -> list[tuple[float, float]]:
        if any(not (0 <= x <= 1 and 0 <= y <= 1) for x, y in polygon):
            raise ValueError("polygon coordinates must be normalized to [0,1]")
        area = abs(
            sum(
                polygon[index][0] * polygon[(index + 1) % len(polygon)][1]
                - polygon[(index + 1) % len(polygon)][0] * polygon[index][1]
                for index in range(len(polygon))
            )
        )
        if area < 1e-6:
            raise ValueError("polygon must enclose a non-zero area")
        return polygon


@app.put("/api/v1/zones/{zone_id}")
def update_zone(
    zone_id: UUID,
    body: ZoneBody,
    request: Request,
    csrf_header: Annotated[str | None, Header(alias="X-CSRF-Token")] = None,
    _user: str = Depends(authenticated),
    db: Session = Depends(get_db),
):
    require_csrf(request, csrf_header or body.csrf_token)
    zone = db.get(ZoneRecord, str(zone_id))
    if zone is None:
        zone = ZoneRecord(
            id=str(zone_id), camera_id=body.camera_id, name=body.name, polygon_json="[]", revision=0
        )
        db.add(zone)
    zone.camera_id = body.camera_id
    zone.name = body.name
    zone.polygon_json = json.dumps(body.polygon)
    zone.revision += 1
    zone.updated_at = datetime.now(timezone.utc)
    db.commit()
    return {"id": zone.id, "revision": zone.revision, "polygon": body.polygon}


@app.get("/api/v1/settings", dependencies=[Depends(authenticated)])
def get_settings(db: Session = Depends(get_db)):
    safe = {}
    for setting in db.scalars(select(SettingRecord)).all():
        if any(
            secret in setting.key.lower() for secret in ("password", "token", "secret", "api_key")
        ):
            continue
        safe[setting.key] = json.loads(setting.value_json)
    return safe


@app.put("/api/v1/settings")
def set_setting(
    request: Request,
    key: Annotated[str, Form(min_length=1, max_length=120)],
    value: Annotated[str, Form(max_length=10000)],
    csrf_token: Annotated[str, Form()],
    _user: str = Depends(authenticated),
    db: Session = Depends(get_db),
):
    require_csrf(request, csrf_token)
    if any(secret in key.lower() for secret in ("password", "token", "secret", "api_key")):
        raise HTTPException(
            422, "secret values must be supplied through environment or secret files"
        )
    try:
        parsed = json.loads(value)
    except json.JSONDecodeError as exc:
        raise HTTPException(422, "value must be valid JSON") from exc
    setting = db.get(SettingRecord, key)
    if setting is None:
        setting = SettingRecord(key=key, value_json=json.dumps(parsed))
        db.add(setting)
    else:
        setting.value_json = json.dumps(parsed)
        setting.updated_at = datetime.now(timezone.utc)
    db.commit()
    return {"key": key, "value": parsed}
