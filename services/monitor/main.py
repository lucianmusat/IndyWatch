from __future__ import annotations

import asyncio
import hmac
import json
import logging
import os
import shutil
import subprocess
import threading
import time
from collections import deque
from contextlib import asynccontextmanager
from datetime import datetime, timezone
from pathlib import Path
from uuid import UUID, uuid4

import httpx
from fastapi import FastAPI, Header, HTTPException, Request
from fastapi.responses import Response, StreamingResponse

from shared.indywatch.config import CAPTURE_SEGMENT_SECONDS, AppConfig
from shared.indywatch.domain import VisitTracker
from shared.indywatch.schemas import Detection, DetectResponse


logging.basicConfig(level=os.environ.get("LOG_LEVEL", "INFO"))
logger = logging.getLogger("indywatch.monitor")


@asynccontextmanager
async def lifespan(_app: FastAPI):
    await monitor.start()
    try:
        yield
    finally:
        await monitor.close()


app = FastAPI(title="IndyWatch Monitor", version="0.1.0", lifespan=lifespan)
DATA_DIR = Path(os.environ.get("INDYWATCH_DATA", "/data")).resolve()
CONFIG_PATH = Path(os.environ.get("INDYWATCH_CONFIG", "/data/config/settings.yaml"))
INFERENCE_URL = os.environ.get("INFERENCE_URL", "http://inference:8082")
BACKEND_URL = os.environ.get("BACKEND_URL", "http://backend:8080")
INTERNAL_TOKEN = os.environ.get("INDYWATCH_INTERNAL_TOKEN", "")


class Monitor:
    def __init__(self) -> None:
        self.config = AppConfig.load(CONFIG_PATH)
        # Keep the rolling 1080p MJPEG buffer in the bounded container tmpfs to
        # avoid continuous writes to the Pi's microSD card.
        self.capture_dir = Path("/tmp/capture")
        self.capture_dir.mkdir(parents=True, exist_ok=True)
        self.latest_jpeg: bytes | None = None
        self.latest_at: datetime | None = None
        self.connected = False
        self.activity = "idle"
        self.last_error: str | None = None
        self.last_detections: list[dict[str, object]] = []
        self.last_detection_at: datetime | None = None
        self.zones: list[dict[str, object]] = []
        self.next_zone_poll = 0.0
        self.dropped_segments = 0
        self.viewers = 0
        self.process: subprocess.Popen | None = None
        self.preview_thread: threading.Thread | None = None
        self.preview_sequence = 0
        self.processed_preview_sequence = 0
        self.client: httpx.AsyncClient | None = None
        self.stop_event = asyncio.Event()
        self.task: asyncio.Task | None = None
        self.ring: deque[tuple[int, Path, float, datetime]] = deque()
        self.processed_index = -1
        self.current_event: dict[str, object] | None = None
        self.current_segment_ids: set[int] = set()
        self.next_inference_at = 0.0
        self.target_classes = frozenset(self.config.inference.target_classes)
        self.tracker = VisitTracker(
            confidence=self.config.inference.confidence,
            disappearance_seconds=self.config.recording.disappearance_seconds,
            suspicious_dwell_seconds=self.config.behaviour.suspicious_dwell_seconds,
            target_classes=self.target_classes,
        )

    def capture_args(self) -> list[str]:
        camera = self.config.camera
        v4l2_format = {"MJPG": "mjpeg", "YUYV": "yuyv422"}[camera.pixel_format]
        args = [
            "ffmpeg",
            "-nostdin",
            "-hide_banner",
            "-loglevel",
            "warning",
            "-y",
            "-f",
            "v4l2",
            "-input_format",
            v4l2_format,
            "-video_size",
            f"{camera.width}x{camera.height}",
            "-framerate",
            str(camera.fps),
            "-i",
            camera.device,
            "-map",
            "0:v:0",
            "-an",
            "-c:v",
            "copy",
            "-f",
            "segment",
            "-segment_time",
            str(CAPTURE_SEGMENT_SECONDS),
            "-segment_format",
            "matroska",
            "-reset_timestamps",
            "0",
            str(self.capture_dir / "%08d.mkv"),
        ]
        if camera.pixel_format == "MJPG":
            # UVC already supplies JPEG packets; copy each packet to the preview
            # pipe without launching a decoder or re-encoding each frame.
            args.extend(
                [
                    "-map",
                    "0:v:0",
                    "-an",
                    "-c:v",
                    "copy",
                    "-flush_packets",
                    "1",
                    "-f",
                    "image2pipe",
                    "pipe:1",
                ]
            )
        else:
            args.extend(
                [
                    "-map",
                    "0:v:0",
                    "-an",
                    "-vf",
                    f"fps={self.config.ui.preview_fps},scale=640:-2",
                    "-c:v",
                    "mjpeg",
                    "-q:v",
                    "5",
                    "-flush_packets",
                    "1",
                    "-f",
                    "image2pipe",
                    "pipe:1",
                ]
            )
        return args

    async def start(self) -> None:
        self.client = httpx.AsyncClient(timeout=self.config.inference.timeout_seconds)
        await self.recover_incomplete_events()
        await self.replay_spool()
        self.task = asyncio.create_task(self.run(), name="camera-capture")

    async def close(self) -> None:
        self.stop_event.set()
        if self.process and self.process.poll() is None:
            self.process.terminate()
            try:
                await asyncio.to_thread(self.process.wait, 5)
            except subprocess.TimeoutExpired:
                self.process.kill()
        if self.task:
            self.task.cancel()
        if self.client:
            await self.client.aclose()

    async def run(self) -> None:
        delay = 1.0
        while not self.stop_event.is_set():
            if self.process is None or self.process.poll() is not None:
                await self._spawn_capture()
                if self.process is None:
                    await asyncio.sleep(delay)
                    delay = min(delay * 2, 30)
                    continue
                delay = 1.0
            await self._scan_segments()
            # Segments are 0.2 s long and inference runs at 1-3 FPS, so a 0.1 s
            # scan cadence keeps up with capture at a fraction of the wakeups.
            await asyncio.sleep(0.1)

    async def _spawn_capture(self) -> None:
        try:
            # FFmpeg starts segment names from zero on each process. Clear only the
            # transient ring directory; active events already own copied segments.
            for old_segment in self.capture_dir.glob("[0-9]*.mkv"):
                old_segment.unlink(missing_ok=True)
            self.ring.clear()
            self.processed_index = -1
            self.process = subprocess.Popen(
                self.capture_args(),
                stdout=subprocess.PIPE,
                stderr=subprocess.DEVNULL,
                bufsize=0,
                start_new_session=True,
            )
            self.preview_thread = threading.Thread(
                target=self._read_preview_stream,
                args=(self.process,),
                daemon=True,
                name="camera-preview-reader",
            )
            self.preview_thread.start()
            self.last_error = None
            logger.info("camera capture started", extra={"device": self.config.camera.device})
        except (OSError, ValueError) as exc:
            self.process = None
            self.connected = False
            self.last_error = str(exc)
            logger.error("camera capture could not start: %s", exc)

    async def _scan_segments(self) -> None:
        # One glob + sort + stem parse per sweep; segments are zero-padded so
        # lexicographic order matches numeric order.
        entries = sorted((int(path.stem), path) for path in self.capture_dir.glob("[0-9]*.mkv"))
        if len(entries) < 2:
            self.connected = bool(
                self.process
                and self.process.poll() is None
                and self.latest_at
                and (datetime.now(timezone.utc) - self.latest_at).total_seconds() <= 5
            )
            await self._process_latest_preview()
            return
        # The newest file may still be open by FFmpeg; consume only closed predecessors.
        complete = entries[:-1]
        latest = complete[-1][0]
        unseen = [entry for entry in complete if entry[0] > self.processed_index]
        if not unseen:
            self._trim_ring()
            self.connected = bool(
                self.process
                and self.process.poll() is None
                and self.latest_at
                and (datetime.now(timezone.utc) - self.latest_at).total_seconds() <= 5
            )
            await self._process_latest_preview()
            return
        for index, path in unseen:
            created = time.monotonic()
            captured_at = datetime.now(timezone.utc)
            self.ring.append((index, path, created, captured_at))
            self.processed_index = index
            self.connected = True
            self._trim_ring()
            await self._append_to_event(index, path)
        await self._process_latest_preview()
        # If files were removed/renumbered after a restart, continue from the current tail.
        if latest < self.processed_index:
            self.processed_index = latest

    def _read_preview_stream(self, process: subprocess.Popen) -> None:
        if process.stdout is None:
            return
        buffer = bytearray()
        while process.poll() is None:
            chunk = process.stdout.read(65536)
            if not chunk:
                return
            buffer.extend(chunk)
            while True:
                start = buffer.find(b"\xff\xd8")
                if start < 0:
                    if buffer and buffer[-1] == 0xFF:
                        del buffer[:-1]
                    else:
                        buffer.clear()
                    break
                end = buffer.find(b"\xff\xd9", start + 2)
                if end < 0:
                    if start:
                        del buffer[:start]
                    if len(buffer) > 12 * 1024 * 1024:
                        buffer.clear()
                    break
                frame = bytes(buffer[start : end + 2])
                del buffer[: end + 2]
                self.latest_jpeg = frame
                self.latest_at = datetime.now(timezone.utc)
                self.preview_sequence += 1
                self.connected = True

    async def _process_latest_preview(self) -> None:
        if not self.latest_jpeg or self.preview_sequence == self.processed_preview_sequence:
            return
        self.processed_preview_sequence = self.preview_sequence
        await self._maybe_detect(self.latest_jpeg, self.latest_at or datetime.now(timezone.utc))

    def _trim_ring(self) -> None:
        cutoff = time.monotonic() - max(30, self.config.recording.pre_roll_seconds + 10)
        while self.ring and self.ring[0][2] < cutoff:
            _, old_path, _, _ = self.ring.popleft()
            try:
                old_path.unlink(missing_ok=True)
            except OSError:
                logger.warning("could not remove old capture segment %s", old_path.name)

    @staticmethod
    def _extract_frame(path: Path) -> bytes | None:
        try:
            result = subprocess.run(
                [
                    "ffmpeg",
                    "-nostdin",
                    "-hide_banner",
                    "-loglevel",
                    "error",
                    "-i",
                    str(path),
                    "-frames:v",
                    "1",
                    "-f",
                    "image2pipe",
                    "-vcodec",
                    "mjpeg",
                    "pipe:1",
                ],
                stdout=subprocess.PIPE,
                stderr=subprocess.PIPE,
                timeout=3,
                check=False,
            )
            return (
                result.stdout
                if result.returncode == 0 and result.stdout.startswith(b"\xff\xd8")
                else None
            )
        except (OSError, subprocess.TimeoutExpired):
            return None

    async def _maybe_detect(self, frame: bytes, captured_at: datetime) -> None:
        now = time.monotonic()
        if now >= self.next_zone_poll:
            self.next_zone_poll = now + 5
            await self._refresh_zones()
        interval = 1 / (
            self.config.inference.active_fps
            if self.tracker.current
            else self.config.inference.idle_fps
        )
        detections: list[Detection] = []
        if now < self.next_inference_at:
            return
        self.next_inference_at = now + interval
        try:
            response = await self.client.post(
                f"{INFERENCE_URL}/v1/detect",
                files={"image": ("frame.jpg", frame, "image/jpeg")},
            )
            response.raise_for_status()
            payload = DetectResponse.model_validate(response.json())
            detections = payload.detections
            self.last_detections = [item.model_dump(by_alias=True) for item in detections]
            self.last_detection_at = captured_at
            detected = [
                item.class_name for item in detections if item.class_name in self.target_classes
            ]
            self.activity = f"{detected[0]} detected" if detected else "clear"
        except Exception as exc:
            self.last_error = f"inference unavailable: {type(exc).__name__}"
            self.activity = "detector unavailable"
        utc = captured_at.isoformat()
        previous_id = self.tracker.current.id if self.tracker.current else None
        visit = self.tracker.update(detections, utc=utc)
        current = self.tracker.current
        if current and current.id != previous_id and self.current_event is None:
            await self._begin_event(current.id, current.started_utc)
        if current:
            self.activity = f"{current.animal} detected" if current.animal else "pet detected"
        if visit and self.tracker.current is None and self.current_event:
            await self._finish_event(visit)

    async def _begin_event(self, event_id: UUID, started_at: str) -> None:
        day = datetime.fromisoformat(started_at).astimezone(timezone.utc).strftime("%Y/%m/%d")
        event_dir = DATA_DIR / "events" / day / str(event_id)
        raw_dir = event_dir / "raw"
        raw_dir.mkdir(parents=True, exist_ok=True)
        self.current_event = {
            "id": str(event_id),
            "dir": event_dir,
            "raw": raw_dir,
            "started_at": started_at,
            "media": [],
            "recording_deadline": time.monotonic()
            + max(
                0, self.config.recording.max_clip_seconds - self.config.recording.pre_roll_seconds
            ),
            "recording_limited": False,
        }
        self.current_segment_ids.clear()
        thumb_path = event_dir / "thumbnail.jpg"
        if self.latest_jpeg:
            thumb_path.write_bytes(self.latest_jpeg)
            self.current_event["media"].append(
                {
                    "id": str(uuid4()),
                    "kind": "thumbnail",
                    "relative_path": str(thumb_path.relative_to(DATA_DIR)),
                    "captured_at": self.latest_at.isoformat() if self.latest_at else started_at,
                    "bytes": thumb_path.stat().st_size,
                }
            )
        self._write_active_manifest()
        pre_roll_cutoff = time.monotonic() - self.config.recording.pre_roll_seconds
        for index, path, created, captured_at in list(self.ring):
            if created >= pre_roll_cutoff:
                await self._copy_segment(index, path, captured_at)

    async def _append_to_event(self, index: int, path: Path) -> None:
        if self.current_event:
            await self._copy_segment(index, path, self.latest_at)

    async def _copy_segment(
        self, index: int, source: Path, captured_at: datetime | None = None
    ) -> None:
        if index in self.current_segment_ids or not self.current_event:
            return
        if time.monotonic() >= self.current_event["recording_deadline"]:
            if not self.current_event["recording_limited"]:
                self.current_event["recording_limited"] = True
                self._write_active_manifest()
            return
        dest = Path(self.current_event["raw"]) / f"segment-{index:08d}.mkv"
        try:
            await asyncio.to_thread(shutil.copyfile, source, dest)
        except OSError as exc:
            self.dropped_segments += 1
            logger.error("event spool copy failed: %s", exc)
            return
        self.current_segment_ids.add(index)
        self.current_event["media"].append(
            {
                "id": str(uuid4()),
                "kind": "raw_segment",
                "relative_path": str(dest.relative_to(DATA_DIR)),
                "captured_at": (captured_at or datetime.now(timezone.utc)).isoformat(),
                "bytes": dest.stat().st_size,
            }
        )
        self._write_active_manifest()

    def _event_manifest(
        self,
        *,
        status: str,
        started_at: str,
        ended_at: str | None,
        rule_label: str,
        zone_dwell_ms: int,
        max_confidence: float,
        animal: str | None = None,
    ) -> dict[str, object]:
        assert self.current_event is not None
        return {
            "id": self.current_event["id"],
            "camera_id": self.config.camera.id,
            "started_at": started_at,
            "ended_at": ended_at,
            "status": status,
            "animal": animal,
            "rule_label": rule_label,
            "zone_dwell_ms": zone_dwell_ms,
            "max_confidence": max_confidence,
            "detector_version": "configured-ncnn",
            "interruption_reason": (
                f"evidence recording capped at {self.config.recording.max_clip_seconds} seconds"
                if self.current_event.get("recording_limited")
                else None
            ),
            "media": self.current_event["media"],
        }

    def _active_manifest(self) -> dict[str, object]:
        assert self.current_event is not None
        return self._event_manifest(
            status="active",
            started_at=str(self.current_event["started_at"]),
            ended_at=None,
            rule_label="unknown",
            zone_dwell_ms=0,
            max_confidence=0,
            animal=self.tracker.current.animal if self.tracker.current else None,
        )

    def _write_active_manifest(self) -> None:
        if not self.current_event:
            return
        path = Path(self.current_event["dir"]) / "active.json"
        tmp = path.with_suffix(".json.tmp")
        tmp.write_text(json.dumps(self._active_manifest(), indent=2), encoding="utf-8")
        tmp.replace(path)

    async def _finish_event(self, visit) -> None:
        if not self.current_event:
            return
        event_dir = Path(self.current_event["dir"])
        manifest = self._event_manifest(
            status="complete",
            started_at=visit.started_utc,
            ended_at=visit.ended_utc or datetime.now(timezone.utc).isoformat(),
            rule_label=visit.rule_label.value,
            zone_dwell_ms=int(visit.zone_dwell_seconds * 1000),
            max_confidence=visit.max_confidence,
            animal=visit.animal,
        )
        tmp = event_dir / "event.json.tmp"
        tmp.write_text(json.dumps(manifest, indent=2), encoding="utf-8")
        tmp.replace(event_dir / "event.json")
        (event_dir / "active.json").unlink(missing_ok=True)
        await self._post_manifest(manifest)
        self.current_event = None
        self.current_segment_ids.clear()

    async def _refresh_zones(self) -> None:
        try:
            response = await self.client.get(
                f"{BACKEND_URL}/internal/zones", headers={"X-Internal-Token": INTERNAL_TOKEN}
            )
            response.raise_for_status()
            zones = response.json()
            first = next(
                (zone for zone in zones if zone.get("camera_id") == self.config.camera.id), None
            )
            if first:
                self.zones = zones
                self.tracker.zone = [tuple(point) for point in first["polygon"]]
            elif not zones:
                self.zones = []
                self.tracker.zone = []
        except Exception as exc:
            logger.debug("zone refresh failed: %s", exc)

    async def _post_manifest(self, manifest: dict[str, object]) -> None:
        try:
            response = await self.client.post(
                f"{BACKEND_URL}/internal/events",
                json=manifest,
                headers={"X-Internal-Token": INTERNAL_TOKEN},
            )
            response.raise_for_status()
        except Exception as exc:
            logger.warning("event spool retained for replay: %s", exc)

    async def replay_spool(self) -> None:
        for manifest_path in (DATA_DIR / "events").glob("**/event.json"):
            try:
                manifest = json.loads(manifest_path.read_text(encoding="utf-8"))
                await self._post_manifest(manifest)
            except (OSError, json.JSONDecodeError):
                logger.exception("invalid event spool manifest %s", manifest_path)

    async def recover_incomplete_events(self) -> None:
        """Turn an interrupted in-progress event into a durable, reviewable record."""
        for active_path in (DATA_DIR / "events").glob("**/active.json"):
            try:
                manifest = json.loads(active_path.read_text(encoding="utf-8"))
                manifest["status"] = "interrupted"
                manifest["ended_at"] = datetime.now(timezone.utc).isoformat()
                manifest["interruption_reason"] = "monitor restarted before the visit completed"
                event_path = active_path.with_name("event.json")
                temporary = event_path.with_suffix(".json.tmp")
                temporary.write_text(json.dumps(manifest, indent=2), encoding="utf-8")
                temporary.replace(event_path)
                active_path.unlink(missing_ok=True)
                await self._post_manifest(manifest)
            except (OSError, json.JSONDecodeError, KeyError):
                logger.exception("could not recover active event %s", active_path)

    def status(self) -> dict[str, object]:
        stale = (
            self.latest_at is None
            or (datetime.now(timezone.utc) - self.latest_at).total_seconds() > 5
        )
        return {
            "connected": self.connected,
            "stale": stale,
            "frame_age_seconds": (datetime.now(timezone.utc) - self.latest_at).total_seconds()
            if self.latest_at
            else None,
            "activity": self.activity,
            "viewers": self.viewers,
            "dropped_segments": self.dropped_segments,
            "last_error": self.last_error,
            "temperature_c": self.temperature(),
            "detections": self.last_detections
            if self.last_detection_at
            and (datetime.now(timezone.utc) - self.last_detection_at).total_seconds() < 2
            else [],
            "detection_age_seconds": (
                datetime.now(timezone.utc) - self.last_detection_at
            ).total_seconds()
            if self.last_detection_at
            else None,
            "zones": self.zones,
        }

    @staticmethod
    def temperature() -> float | None:
        try:
            return int(Path("/sys/class/thermal/thermal_zone0/temp").read_text().strip()) / 1000
        except (OSError, ValueError):
            return None


monitor = Monitor()
viewer_lock = asyncio.Lock()


@app.get("/health")
def health() -> dict[str, str]:
    return {"status": "ok"}


@app.get("/ready")
def ready() -> Response:
    if monitor.process is None:
        return Response(status_code=503)
    return Response(status_code=200)


@app.get("/status")
def status() -> dict[str, object]:
    return monitor.status()


@app.get("/preview/live")
async def live(request: Request):
    async with viewer_lock:
        if monitor.viewers >= monitor.config.ui.max_viewers:
            raise HTTPException(503, "preview viewer limit reached")
        monitor.viewers += 1

    async def frames():
        last_frame = None
        interval = 1 / monitor.config.ui.preview_fps
        try:
            while not await request.is_disconnected():
                frame = monitor.latest_jpeg
                if frame and frame is not last_frame:
                    yield (
                        b"--frame\r\nContent-Type: image/jpeg\r\nCache-Control: no-store\r\n\r\n"
                        + frame
                        + b"\r\n"
                    )
                    last_frame = frame
                await asyncio.sleep(interval)
        finally:
            async with viewer_lock:
                monitor.viewers = max(0, monitor.viewers - 1)

    return StreamingResponse(
        frames(),
        media_type="multipart/x-mixed-replace; boundary=frame",
        headers={"Cache-Control": "no-store"},
    )


@app.post("/snapshot")
async def snapshot(x_internal_token: str | None = Header(default=None, alias="X-Internal-Token")):
    if (
        not INTERNAL_TOKEN
        or not x_internal_token
        or not hmac.compare_digest(x_internal_token.encode("utf-8"), INTERNAL_TOKEN.encode("utf-8"))
    ):
        raise HTTPException(401, "internal auth failed")
    if not monitor.latest_jpeg or monitor.status()["stale"]:
        raise HTTPException(503, "no fresh camera frame")
    path = (
        DATA_DIR
        / "snapshots"
        / f"manual-{datetime.now(timezone.utc).strftime('%Y%m%dT%H%M%S')}.jpg"
    )
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_bytes(monitor.latest_jpeg)
    return {"path": str(path.relative_to(DATA_DIR)), "captured_at": monitor.latest_at.isoformat()}
