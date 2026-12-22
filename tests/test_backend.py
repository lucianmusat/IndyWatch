"""API-level tests for the dashboard backend.

``services.backend.db`` and ``services.backend.main`` read environment
variables at import time, so the fixture points them at a temporary data
directory, reloads both modules, builds the schema through the real Alembic
migration (which exercises ``0001_initial``), and serves the app via
TestClient.
"""

import base64
import importlib
import json
import re
from pathlib import Path
from uuid import uuid4

import pytest
from fastapi.testclient import TestClient


PROJECT_ROOT = Path(__file__).resolve().parents[1]
AUTH = ("tester", "correct-horse-battery-staple")
INTERNAL_TOKEN = "test-internal-token"
CSRF_RE = re.compile(r'window\.INDYWATCH_CSRF\s*=\s*"([^"]+)"')


@pytest.fixture()
def backend(tmp_path: Path, monkeypatch: pytest.MonkeyPatch):
    monkeypatch.chdir(PROJECT_ROOT)
    monkeypatch.setenv("INDYWATCH_DATA", str(tmp_path))
    monkeypatch.setenv("DATABASE_URL", f"sqlite:///{tmp_path / 'indywatch.db'}")
    monkeypatch.setenv("DASHBOARD_USER", AUTH[0])
    monkeypatch.setenv("DASHBOARD_PASSWORD", AUTH[1])
    monkeypatch.setenv("SESSION_SECRET", "test-session-secret")
    monkeypatch.setenv("INDYWATCH_INTERNAL_TOKEN", INTERNAL_TOKEN)
    monkeypatch.setenv("MONITOR_URL", "http://monitor.invalid")

    import services.backend.db as db_module

    importlib.reload(db_module)

    # Build the schema through the real migration so 0001_initial is tested.
    # A Config without an ini file keeps alembic from reconfiguring logging.
    from alembic import command
    from alembic.config import Config

    alembic_config = Config()
    alembic_config.set_main_option("script_location", str(PROJECT_ROOT / "migrations"))
    command.upgrade(alembic_config, "head")

    import services.backend.main as main_module

    importlib.reload(main_module)
    with TestClient(main_module.app) as client:
        yield client, main_module


def login(client) -> None:
    response = client.post(
        "/login", data={"username": AUTH[0], "password": AUTH[1]}, follow_redirects=False
    )
    assert response.status_code == 303


def get_csrf(client) -> str:
    login(client)
    page = client.get("/")
    assert page.status_code == 200
    match = CSRF_RE.search(page.text)
    assert match, "dashboard did not embed a CSRF token"
    return match.group(1)


def internal_payload(event_id, **overrides):
    payload = {
        "id": str(event_id),
        "camera_id": "hallway",
        "started_at": "2026-12-01T10:00:00+00:00",
        "ended_at": "2026-12-01T10:00:30+00:00",
        "status": "complete",
        "rule_label": "walking",
        "zone_dwell_ms": 1200,
        "max_confidence": 0.61,
        "detector_version": "nanodet-test",
        "media": [],
    }
    payload.update(overrides)
    return payload


def post_event(client, event_id, **overrides):
    return client.post(
        "/internal/events",
        json=internal_payload(event_id, **overrides),
        headers={"X-Internal-Token": INTERNAL_TOKEN},
    )


def clip_media(event_id):
    return [
        {
            "id": str(uuid4()),
            "kind": "clip",
            "relative_path": f"events/2026-12-01/{event_id}/clip.mp4",
            "bytes": 15,
        }
    ]


def test_health_and_ready(backend) -> None:
    client, _ = backend
    assert client.get("/health").json() == {"status": "ok"}
    assert client.get("/ready").json() == {"status": "ready"}


def test_dashboard_requires_auth(backend) -> None:
    client, _ = backend
    response = client.get("/", follow_redirects=False)
    assert response.status_code == 302
    assert response.headers["location"].startswith("/login?next=%2F")
    # Browser-cached Basic credentials must not re-authenticate pages.
    assert client.get("/", auth=AUTH, follow_redirects=False).status_code == 302
    login(client)
    assert client.get("/").status_code == 200


def test_login_page_is_public(backend) -> None:
    client, _ = backend
    response = client.get("/login")
    assert response.status_code == 200
    assert 'action="/login"' in response.text


def test_login_rejects_invalid_credentials(backend) -> None:
    client, _ = backend
    response = client.post(
        "/login", data={"username": AUTH[0], "password": "wrong"}, follow_redirects=False
    )
    assert response.status_code == 401
    assert "Invalid username or password." in response.text
    assert client.get("/", follow_redirects=False).status_code == 302


def test_login_sets_session_cookie(backend) -> None:
    client, _ = backend
    response = client.post(
        "/login",
        data={"username": AUTH[0], "password": AUTH[1], "next": "/camera"},
        follow_redirects=False,
    )
    assert response.status_code == 303
    assert response.headers["location"] == "/camera"
    assert client.get("/").status_code == 200
    assert client.get("/camera").status_code == 200
    assert client.get("/api/v1/events").status_code == 200
    assert client.get("/login", follow_redirects=False).status_code == 303


def test_login_rejects_open_redirect_targets(backend) -> None:
    client, _ = backend
    for target in ("//evil.example", "https://evil.example", "/\\evil.example"):
        response = client.post(
            "/login",
            data={"username": AUTH[0], "password": AUTH[1], "next": target},
            follow_redirects=False,
        )
        assert response.status_code == 303
        assert response.headers["location"] == "/"


def test_logout_clears_session(backend) -> None:
    client, _ = backend
    login(client)
    assert client.get("/").status_code == 200
    response = client.post("/logout", follow_redirects=False)
    assert response.status_code == 303
    assert response.headers["location"] == "/login"
    assert client.get("/", follow_redirects=False).status_code == 302


def test_metrics_requires_auth_and_counts_events(backend) -> None:
    client, _ = backend
    assert client.get("/metrics").status_code == 401
    response = client.get("/metrics", auth=AUTH)
    assert response.status_code == 200
    assert response.text == "indywatch_events_total 0\n"


def test_non_ascii_credentials_fail_closed(backend) -> None:
    client, _ = backend
    token = base64.b64encode("tester:pässwörd".encode("utf-8")).decode("ascii")
    response = client.get("/metrics", headers={"Authorization": f"Basic {token}"})
    # Regression under test: compare_digest on non-ASCII str used to raise
    # TypeError and surface as a 500; any clean 4xx here is correct.
    assert response.status_code < 500


def test_internal_endpoint_requires_token(backend) -> None:
    client, _ = backend
    event_id = uuid4()
    assert client.post("/internal/events", json=internal_payload(event_id)).status_code == 401
    wrong = client.post(
        "/internal/events", json=internal_payload(event_id), headers={"X-Internal-Token": "wrong"}
    )
    assert wrong.status_code == 401
    assert post_event(client, event_id).status_code == 200


def test_event_roundtrip(backend) -> None:
    client, _ = backend
    event_id = uuid4()
    response = post_event(client, event_id, media=clip_media(event_id))
    assert response.json() == {"id": str(event_id), "status": "complete"}
    events = client.get("/api/v1/events", auth=AUTH).json()
    assert [item["id"] for item in events] == [str(event_id)]
    assert events[0]["media"][0]["kind"] == "clip"
    assert client.get(f"/api/v1/events/{event_id}", auth=AUTH).status_code == 200
    assert client.get(f"/api/v1/events/{uuid4()}", auth=AUTH).status_code == 404


def test_list_events_rejects_malformed_before(backend) -> None:
    client, _ = backend
    response = client.get("/api/v1/events", params={"before": "not-a-date"}, auth=AUTH)
    assert response.status_code == 422


def test_deleted_events_are_not_recreated(backend) -> None:
    client, main = backend
    event_id = uuid4()
    assert post_event(client, event_id).status_code == 200
    delete = client.delete(
        f"/internal/events/{event_id}", headers={"X-Internal-Token": INTERNAL_TOKEN}
    )
    assert delete.json() == {"deleted": True}
    replay = post_event(client, event_id)
    assert replay.json() == {"id": str(event_id), "deleted": True}
    assert client.get("/api/v1/events", auth=AUTH).json() == []
    assert (main.DELETED_EVENTS_DIR / f"{event_id}.deleted").exists()


def test_bulk_delete_stages_files_and_marks_tombstone(backend, tmp_path: Path) -> None:
    client, main = backend
    event_id = uuid4()
    event_dir = tmp_path / "events" / "2026-12-01" / str(event_id)
    event_dir.mkdir(parents=True)
    (event_dir / "event.json").write_text(json.dumps({"id": str(event_id)}), encoding="utf-8")
    (event_dir / "clip.mp4").write_bytes(b"fake clip bytes")
    assert post_event(client, event_id, media=clip_media(event_id)).status_code == 200

    # Without a CSRF token the request is rejected and nothing is deleted.
    rejected = client.post(
        "/api/v1/events/bulk-delete", json={"event_ids": [str(event_id)]}, auth=AUTH
    )
    assert rejected.status_code == 403
    assert event_dir.exists()

    response = client.post(
        "/api/v1/events/bulk-delete",
        json={"event_ids": [str(event_id)]},
        headers={"X-CSRF-Token": get_csrf(client)},
        auth=AUTH,
    )
    assert response.status_code == 200
    assert response.json() == {"deleted": [str(event_id)], "cleanup_pending": []}
    assert not event_dir.exists()
    assert (main.DELETED_EVENTS_DIR / f"{event_id}.deleted").exists()


def test_review_updates_labels(backend) -> None:
    client, _ = backend
    event_id = uuid4()
    assert post_event(client, event_id).status_code == 200
    response = client.put(
        f"/api/v1/events/{event_id}/review",
        json={
            "label": "false_positive_person",
            "note": "human walked by",
            "csrf_token": get_csrf(client),
        },
        auth=AUTH,
    )
    assert response.status_code == 200
    body = client.get(f"/api/v1/events/{event_id}", auth=AUTH).json()
    assert body["reviewed_label"] == "false_positive_person"
    assert body["review_status"] == "reviewed"


def test_event_animal_roundtrip(backend) -> None:
    client, _ = backend
    event_id = uuid4()
    assert post_event(client, event_id, animal="dog").status_code == 200
    body = client.get(f"/api/v1/events/{event_id}", auth=AUTH).json()
    assert body["animal"] == "dog"
    # Events ingested without an animal keep None, not a crash.
    other_id = uuid4()
    assert post_event(client, other_id).status_code == 200
    assert client.get(f"/api/v1/events/{other_id}", auth=AUTH).json()["animal"] is None


def create_pet(client, name: str, **extra):
    return client.post(
        "/api/v1/pets",
        json={"name": name, **extra},
        headers={"X-CSRF-Token": get_csrf(client)},
        auth=AUTH,
    )


def test_pet_crud_rejects_duplicates_and_requires_csrf(backend) -> None:
    client, _ = backend
    rejected = client.post("/api/v1/pets", json={"name": "Buddy"}, auth=AUTH)
    assert rejected.status_code == 403
    created = create_pet(client, "Buddy", species="cat")
    assert created.status_code == 200
    pet_id = created.json()["id"]
    duplicate = create_pet(client, "  Buddy  ")
    assert duplicate.status_code == 409
    listing = client.get("/api/v1/pets", auth=AUTH).json()
    assert [item["name"] for item in listing] == ["Buddy"]
    renamed = client.put(
        f"/api/v1/pets/{pet_id}",
        json={"name": "Buddy Jr"},
        headers={"X-CSRF-Token": get_csrf(client)},
        auth=AUTH,
    )
    assert renamed.status_code == 200
    assert renamed.json()["name"] == "Buddy Jr"
    deleted = client.delete(
        f"/api/v1/pets/{pet_id}",
        headers={"X-CSRF-Token": get_csrf(client)},
        auth=AUTH,
    )
    assert deleted.json() == {"deleted": True}
    assert client.get("/api/v1/pets", auth=AUTH).json() == []


def test_review_assigns_pet_and_delete_unassigns(backend) -> None:
    client, _ = backend
    event_id = uuid4()
    assert post_event(client, event_id).status_code == 200
    pet_id = create_pet(client, "Buddy").json()["id"]
    response = client.put(
        f"/api/v1/events/{event_id}/review",
        json={"label": "walking", "pet_id": pet_id, "csrf_token": get_csrf(client)},
        auth=AUTH,
    )
    assert response.status_code == 200
    assert response.json()["pet_name"] == "Buddy"
    internal = client.get(
        f"/internal/events/{event_id}", headers={"X-Internal-Token": INTERNAL_TOKEN}
    )
    assert internal.json() == {"id": str(event_id), "pet_name": "Buddy"}
    # Deleting the pet unassigns the event instead of failing or orphaning it.
    assert (
        client.delete(
            f"/api/v1/pets/{pet_id}",
            headers={"X-CSRF-Token": get_csrf(client)},
            auth=AUTH,
        ).status_code
        == 200
    )
    body = client.get(f"/api/v1/events/{event_id}", auth=AUTH).json()
    assert body["pet_id"] is None
    assert body["pet_name"] is None


def test_review_rejects_unknown_pet(backend) -> None:
    client, _ = backend
    event_id = uuid4()
    assert post_event(client, event_id).status_code == 200
    response = client.put(
        f"/api/v1/events/{event_id}/review",
        json={"label": "walking", "pet_id": str(uuid4()), "csrf_token": get_csrf(client)},
        auth=AUTH,
    )
    assert response.status_code == 404


def test_dashboard_pet_filter(backend) -> None:
    client, _ = backend
    pet_id = create_pet(client, "Buddy").json()["id"]
    assigned_id, unassigned_id = uuid4(), uuid4()
    assert post_event(client, assigned_id).status_code == 200
    assert post_event(client, unassigned_id).status_code == 200
    assert (
        client.put(
            f"/api/v1/events/{assigned_id}/review",
            json={"label": "walking", "pet_id": pet_id, "csrf_token": get_csrf(client)},
            auth=AUTH,
        ).status_code
        == 200
    )
    assert client.get("/api/v1/events", params={"pet": pet_id}, auth=AUTH).json() == [
        item
        for item in client.get("/api/v1/events", auth=AUTH).json()
        if item["id"] == str(assigned_id)
    ]
    unassigned = client.get("/api/v1/events", params={"pet": "none"}, auth=AUTH).json()
    assert [item["id"] for item in unassigned] == [str(unassigned_id)]
    page = client.get("/", params={"pet": pet_id})
    assert page.status_code == 200
    assert "Buddy" in page.text


def test_review_form_pet_default_and_disabled(backend) -> None:
    client, _ = backend
    event_id = uuid4()
    assert post_event(client, event_id).status_code == 200
    login(client)

    # No pets registered: the select is disabled.
    page = client.get(f"/events/{event_id}")
    assert 'name="pet_id" disabled' in page.text

    # Registration order (not alphabetical) decides the default.
    zoe_id = create_pet(client, "Zoe").json()["id"]
    amy_id = create_pet(client, "Amy").json()["id"]
    page = client.get(f"/events/{event_id}")
    assert f'value="{zoe_id}" selected' in page.text
    assert f'value="{amy_id}" selected' not in page.text

    # An explicit assignment wins over the default.
    assert (
        client.put(
            f"/api/v1/events/{event_id}/review",
            json={"label": "walking", "pet_id": amy_id, "csrf_token": get_csrf(client)},
            auth=AUTH,
        ).status_code
        == 200
    )
    page = client.get(f"/events/{event_id}")
    assert f'value="{amy_id}" selected' in page.text
    assert f'value="{zoe_id}" selected' not in page.text
