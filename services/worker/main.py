from __future__ import annotations

import asyncio
import json
import logging
import os
import shutil
import smtplib
import subprocess
import time
from datetime import datetime
from email.message import EmailMessage
from pathlib import Path
from typing import Any
from uuid import UUID, uuid5

import httpx

from shared.indywatch.config import CAPTURE_SEGMENT_SECONDS, AppConfig


logging.basicConfig(level=os.environ.get("LOG_LEVEL", "INFO"))
logger = logging.getLogger("indywatch.worker")
DATA_DIR = Path(os.environ.get("INDYWATCH_DATA", "/data")).resolve()
EVENTS_DIR = DATA_DIR / "events"
DELETED_MARKERS_DIR = DATA_DIR / ".deleted-events"
BACKEND_URL = os.environ.get("BACKEND_URL", "http://backend:8080")
INTERNAL_TOKEN = os.environ.get("INDYWATCH_INTERNAL_TOKEN", "")
SMTP_HOST = os.environ.get("SMTP_HOST", "")
SMTP_PORT = int(os.environ.get("SMTP_PORT", "587"))
SMTP_USERNAME = os.environ.get("SMTP_USERNAME", "")
SMTP_PASSWORD = os.environ.get("SMTP_PASSWORD", "")
SMTP_FROM = os.environ.get("SMTP_FROM", "indywatch@localhost")
ALERT_TO = os.environ.get("ALERT_TO", "")
DASHBOARD_URL = os.environ.get("DASHBOARD_URL", "http://localhost:8080")
APP_CONFIG = AppConfig.load()


def _setting_from_env_or_config(env_name: str, yaml_key: str, config_value: int) -> int:
    """Prefer settings.yaml; honor the legacy environment override with a warning."""
    raw = os.environ.get(env_name)
    if raw is None:
        return config_value
    logger.warning(
        "%s environment variable is deprecated; configure recording.%s in the settings file instead "
        "(honoring %s for now)",
        env_name,
        yaml_key,
        raw,
    )
    try:
        return int(raw)
    except ValueError:
        logger.warning(
            "ignoring invalid %s=%r; using the settings file value %s", env_name, raw, config_value
        )
        return config_value


RETENTION_DAYS = _setting_from_env_or_config(
    "RETENTION_DAYS", "retention_days", APP_CONFIG.recording.retention_days
)
MAX_STORAGE_GB = _setting_from_env_or_config(
    "MAX_STORAGE_GB", "max_storage_gb", APP_CONFIG.recording.max_storage_gb
)
MIN_FREE_GB = _setting_from_env_or_config(
    "MIN_FREE_GB", "min_free_gb", APP_CONFIG.recording.min_free_gb
)
MAX_CLIP_SECONDS = _setting_from_env_or_config(
    "MAX_CLIP_SECONDS", "max_clip_seconds", APP_CONFIG.recording.max_clip_seconds
)
RETENTION_CHECK_INTERVAL = 600
FULL_RESYNC_SECONDS = 900
last_retention_check = 0.0
last_full_resync = 0.0
# manifest path -> (mtime_ns, size) of its last successful backend sync, so the
# 5-second spool loop does not re-POST unchanged manifests forever.
SYNCED: dict[str, tuple[int, int]] = {}


def load_manifest(path: Path) -> dict[str, Any] | None:
    try:
        value = json.loads(path.read_text(encoding="utf-8"))
        return value if isinstance(value, dict) else None
    except (OSError, json.JSONDecodeError):
        logger.exception("invalid event manifest %s", path)
        return None


def convert_event(manifest_path: Path, manifest: dict[str, Any]) -> bool:
    raw_files = [
        (DATA_DIR / item["relative_path"]).resolve()
        for item in manifest.get("media", [])
        if item.get("kind") == "raw_segment"
    ]
    raw_files = [path for path in raw_files if path.is_file() and path.is_relative_to(DATA_DIR)]
    if not raw_files:
        return False
    raw_files.sort()
    group_size = max(1, int(MAX_CLIP_SECONDS / CAPTURE_SEGMENT_SECONDS))
    clips: list[dict[str, Any]] = []
    temporary: Path | None = None
    try:
        already = {
            item.get("relative_path")
            for item in manifest.get("media", [])
            if item.get("kind") == "clip"
        }
        for clip_number, start in enumerate(range(0, len(raw_files), group_size), start=1):
            group = raw_files[start : start + group_size]
            output = manifest_path.parent / f"clip-{clip_number:03d}.mp4"
            relative = str(output.relative_to(DATA_DIR))
            if relative in already and output.is_file():
                continue
            list_path = manifest_path.parent / f"concat-{clip_number:03d}.txt"
            list_path.write_text(
                "".join(f"file '{path.as_posix()}'\n" for path in group), encoding="utf-8"
            )
            temporary = output.with_suffix(".mp4.tmp")
            command = [
                "ffmpeg",
                "-nostdin",
                "-hide_banner",
                "-loglevel",
                "error",
                "-y",
                "-f",
                "concat",
                "-safe",
                "0",
                "-i",
                str(list_path),
                "-vf",
                "setpts=N/(15*TB),fps=15,format=yuv420p",
                "-an",
                "-c:v",
                "libx264",
                "-threads",
                "2",
                "-preset",
                "ultrafast",
                "-tune",
                "zerolatency",
                "-b:v",
                "2M",
                "-movflags",
                "+faststart",
                "-f",
                "mp4",
                str(temporary),
            ]
            process = subprocess.run(
                command,
                check=False,
                capture_output=True,
                timeout=600,
                preexec_fn=lambda: os.nice(10),
            )
            if process.returncode != 0:
                logger.error(
                    "event conversion failed: %s", process.stderr.decode(errors="replace")[-1000:]
                )
                temporary.unlink(missing_ok=True)
                return False
            probe = subprocess.run(
                [
                    "ffprobe",
                    "-v",
                    "error",
                    "-show_entries",
                    "format=duration",
                    "-of",
                    "default=nw=1:nk=1",
                    str(temporary),
                ],
                capture_output=True,
                text=True,
                timeout=15,
                check=False,
            )
            duration = float(probe.stdout.strip() or 0) if probe.returncode == 0 else 0
            if duration <= 0 or duration > MAX_CLIP_SECONDS + 1:
                logger.error("converted clip failed duration validation: %s", probe.stderr[-1000:])
                temporary.unlink(missing_ok=True)
                return False
            temporary.replace(output)
            list_path.unlink(missing_ok=True)
            clips.append(
                {
                    "id": str(uuid5(UUID(manifest["id"]), f"clip-{clip_number}")),
                    "kind": "clip",
                    "relative_path": relative,
                    "captured_at": manifest.get("started_at"),
                    "duration_ms": int(duration * 1000),
                    "bytes": output.stat().st_size,
                }
            )
        manifest["media"].extend(clips)
        manifest["media"] = [
            item for item in manifest["media"] if item.get("kind") != "raw_segment"
        ]
        atomic_json(manifest_path, manifest)
        for raw_path in raw_files:
            raw_path.unlink(missing_ok=True)
        return True
    except (OSError, subprocess.TimeoutExpired, ValueError) as exc:
        logger.exception("event conversion exception: %s", exc)
        if temporary is not None:
            temporary.unlink(missing_ok=True)
        return False


def atomic_json(path: Path, value: dict[str, Any]) -> None:
    temporary = path.with_suffix(path.suffix + ".tmp")
    temporary.write_text(json.dumps(value, indent=2), encoding="utf-8")
    temporary.replace(path)


async def sync_event(manifest: dict[str, Any]) -> bool:
    """POST one manifest to the backend. Returns True only on a confirmed sync."""
    if not INTERNAL_TOKEN:
        return False
    try:
        async with httpx.AsyncClient(timeout=10) as client:
            response = await client.post(
                f"{BACKEND_URL}/internal/events",
                json=manifest,
                headers={"X-Internal-Token": INTERNAL_TOKEN},
            )
            response.raise_for_status()
        return True
    except httpx.HTTPError:
        logger.exception("event sync failed; manifest retained for retry")
        return False


def _manifest_identity(path: Path) -> tuple[int, int] | None:
    try:
        stat = path.stat()
    except OSError:
        return None
    return stat.st_mtime_ns, stat.st_size


def send_alert(manifest: dict[str, Any], manifest_path: Path) -> bool:
    if not SMTP_HOST or not ALERT_TO or manifest.get("rule_label") != "suspicious":
        return True
    marker = manifest_path.parent / "notification-suspicious.sent"
    if marker.exists():
        return True
    pet_name: str | None = None
    try:
        response = httpx.get(
            f"{BACKEND_URL}/internal/events/{manifest['id']}",
            headers={"X-Internal-Token": INTERNAL_TOKEN},
            timeout=5,
        )
        if response.is_success:
            pet_name = response.json().get("pet_name")
    except httpx.HTTPError:
        logger.debug("pet lookup failed for event %s; alerting without a pet name", manifest["id"])
    message = EmailMessage()
    subject_pet = f" ({pet_name})" if pet_name else ""
    message["Subject"] = (
        f"IndyWatch: suspicious activity{subject_pet} at {manifest.get('started_at')}"
    )
    message["From"] = SMTP_FROM
    message["To"] = ALERT_TO
    message["Message-ID"] = f"<indywatch-{manifest['id']}-suspicious@local>"
    pet_line = f"Pet: {pet_name}\n" if pet_name else ""
    message.set_content(
        "A rule-based monitor marked a visit for review. This is not a confirmed urination event.\n\n"
        f"Started: {manifest.get('started_at')}\n"
        f"{pet_line}"
        f"Zone dwell: {manifest.get('zone_dwell_ms', 0) / 1000:.1f} seconds\n"
        f"Review: {DASHBOARD_URL}/api/v1/events/{manifest['id']}\n"
    )
    snapshot = next(
        (item for item in manifest.get("media", []) if item.get("kind") == "thumbnail"), None
    )
    if snapshot:
        snapshot_path = (DATA_DIR / snapshot["relative_path"]).resolve()
        if snapshot_path.is_file() and snapshot_path.is_relative_to(DATA_DIR):
            message.add_attachment(
                snapshot_path.read_bytes(), maintype="image", subtype="jpeg", filename="visit.jpg"
            )
    try:
        with smtplib.SMTP(SMTP_HOST, SMTP_PORT, timeout=15) as smtp:
            smtp.starttls()
            if SMTP_USERNAME:
                smtp.login(SMTP_USERNAME, SMTP_PASSWORD)
            smtp.send_message(message)
        marker.write_text("sent\n", encoding="utf-8")
        return True
    except (OSError, smtplib.SMTPException):
        logger.exception("SMTP delivery failed")
        return False


async def process_spool() -> None:
    global last_full_resync
    now = time.time()
    full_resync = now - last_full_resync >= FULL_RESYNC_SECONDS
    if full_resync:
        last_full_resync = now
    seen: set[str] = set()
    for path in EVENTS_DIR.glob("**/event.json"):
        manifest = load_manifest(path)
        if not manifest:
            continue
        key = str(path)
        seen.add(key)
        raw_pending = any(item.get("kind") == "raw_segment" for item in manifest.get("media", []))
        has_clip = any(item.get("kind") == "clip" for item in manifest.get("media", []))
        if raw_pending and not has_clip:
            if not await asyncio.to_thread(convert_event, path, manifest):
                continue
        # Sync only when the manifest changed since the last confirmed sync, or
        # on the periodic full re-sync that heals races where the monitor's
        # restart replay POSTed a stale raw-segment manifest after we converted.
        identity = _manifest_identity(path)
        if full_resync or (identity is not None and SYNCED.get(key) != identity):
            if identity is not None and await sync_event(manifest):
                SYNCED[key] = identity
        if manifest.get("status") == "complete" and manifest.get("rule_label") == "suspicious":
            marker = path.parent / "notification-suspicious.sent"
            if not marker.exists() and not await asyncio.to_thread(send_alert, manifest, path):
                logger.warning("alert delivery failed for %s; will retry", path.parent.name)
    for stale in [key for key in SYNCED if key not in seen]:
        del SYNCED[stale]
    await enforce_retention()


async def enforce_retention() -> None:
    global last_retention_check
    now = time.time()
    if now - last_retention_check < RETENTION_CHECK_INTERVAL:
        return
    last_retention_check = now
    cutoff = time.time() - RETENTION_DAYS * 86400
    candidates: list[tuple[float, Path, dict[str, Any]]] = []
    for path in EVENTS_DIR.glob("*/*/*/event.json"):
        try:
            manifest = load_manifest(path)
            if not manifest or manifest.get("pinned") or (path.parent / ".pinned").exists():
                continue
            started = datetime_timestamp(manifest.get("started_at"))
            candidates.append((started, path, manifest))
        except (OSError, ValueError):
            logger.exception("retention cleanup failed for %s", path.parent)
    candidates.sort(key=lambda item: item[0])
    quota_bytes = MAX_STORAGE_GB * 1024**3
    min_free_bytes = MIN_FREE_GB * 1024**3
    event_bytes = sum(
        file.stat().st_size
        for directory in EVENTS_DIR.glob("*/*/*")
        if directory.is_dir()
        for file in directory.rglob("*")
        if file.is_file()
    )
    for started, manifest_path, manifest in candidates:
        disk_low = shutil.disk_usage(DATA_DIR).free < min_free_bytes
        over_quota = event_bytes > quota_bytes
        if started >= cutoff and not disk_low and not over_quota:
            break
        try:
            if not await delete_event_from_backend(manifest.get("id")):
                continue
            directory = manifest_path.parent
            removed_bytes = sum(
                file.stat().st_size for file in directory.rglob("*") if file.is_file()
            )
            await asyncio.to_thread(shutil.rmtree, directory)
            event_bytes = max(0, event_bytes - removed_bytes)
            logger.info("retention removed event %s (%d bytes)", manifest.get("id"), removed_bytes)
        except OSError:
            logger.exception("retention cleanup failed for %s", manifest_path.parent)
    await sweep_deleted_markers(cutoff)


async def sweep_deleted_markers(cutoff: float) -> None:
    """Tombstone markers only matter while a deleted event might still replay."""
    for marker in DELETED_MARKERS_DIR.glob("*.deleted"):
        try:
            if marker.stat().st_mtime < cutoff:
                marker.unlink(missing_ok=True)
        except OSError:
            logger.debug("could not sweep deleted-event marker %s", marker)


async def delete_event_from_backend(event_id: str | None) -> bool:
    if not event_id or not INTERNAL_TOKEN:
        return False
    try:
        async with httpx.AsyncClient(timeout=10) as client:
            response = await client.delete(
                f"{BACKEND_URL}/internal/events/{event_id}",
                headers={"X-Internal-Token": INTERNAL_TOKEN},
            )
            response.raise_for_status()
            return True
    except httpx.HTTPError:
        logger.exception("could not delete expired event %s from backend", event_id)
        return False


def datetime_timestamp(value: str | None) -> float:
    if not value:
        return time.time()
    return datetime.fromisoformat(value.replace("Z", "+00:00")).timestamp()


async def run() -> None:
    if not INTERNAL_TOKEN:
        logger.warning(
            "INDYWATCH_INTERNAL_TOKEN is not set; events will not sync to the backend "
            "and retention cannot delete database rows"
        )
    while True:
        await process_spool()
        await asyncio.sleep(5)


if __name__ == "__main__":
    asyncio.run(run())
