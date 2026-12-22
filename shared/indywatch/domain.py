from __future__ import annotations

from collections import deque
from dataclasses import dataclass, field
from enum import StrEnum
from time import monotonic
from typing import Iterable
from uuid import UUID, uuid4

from .schemas import Detection, Label


class EventState(StrEnum):
    IDLE = "idle"
    CANDIDATE = "candidate"
    ACTIVE = "active"
    POST_ROLL = "post_roll"


@dataclass(slots=True)
class Visit:
    id: UUID
    started_monotonic: float
    last_seen_monotonic: float
    started_utc: str
    ended_utc: str | None = None
    state: EventState = EventState.CANDIDATE
    detections: list[dict[str, object]] = field(default_factory=list)
    max_confidence: float = 0.0
    zone_dwell_seconds: float = 0.0
    rule_label: Label = Label.UNKNOWN
    animal: str | None = None
    media_paths: list[str] = field(default_factory=list)


def point_in_polygon(point: tuple[float, float], polygon: list[tuple[float, float]]) -> bool:
    """Ray casting for normalized x/y coordinates."""
    x, y = point
    inside = False
    previous = polygon[-1] if polygon else (0.0, 0.0)
    for current in polygon:
        x1, y1 = previous
        x2, y2 = current
        if (y1 > y) != (y2 > y):
            crossing_x = (x2 - x1) * (y - y1) / ((y2 - y1) or 1e-12) + x1
            if x < crossing_x:
                inside = not inside
        previous = current
    return inside


class VisitTracker:
    """Single-camera pet visit state machine with confirmation and grace periods."""

    def __init__(
        self,
        *,
        confidence: float = 0.5,
        confirmation_frames: int = 2,
        disappearance_seconds: float = 5,
        suspicious_dwell_seconds: float = 5,
        zone: list[tuple[float, float]] | None = None,
        target_classes: Iterable[str] = ("cat",),
    ) -> None:
        self.confidence = confidence
        self.target_classes = frozenset(target_classes)
        self.confirmation_frames = confirmation_frames
        self.disappearance_seconds = disappearance_seconds
        self.suspicious_dwell_seconds = suspicious_dwell_seconds
        self.zone = zone or []
        self.state = EventState.IDLE
        self.pending: list[tuple[float, str, Detection]] = []
        self.current: Visit | None = None
        # Recent history for callers that inspect finished visits; bounded so a
        # long-running monitor cannot grow this without limit.
        self.completed: deque[Visit] = deque(maxlen=64)

    def update(
        self, detections: Iterable[Detection], *, now: float | None = None, utc: str
    ) -> Visit | None:
        timestamp = monotonic() if now is None else now
        pets = [
            d
            for d in detections
            if d.class_name in self.target_classes and d.confidence >= self.confidence
        ]
        if not pets:
            return self._missing(timestamp, utc)

        best = max(pets, key=lambda detection: detection.confidence)
        if self.current is None:
            self.pending.append((timestamp, utc, best))
            self.pending = self.pending[-self.confirmation_frames :]
            if len(self.pending) < self.confirmation_frames:
                self.state = EventState.CANDIDATE
                return None
            self.current = Visit(
                id=uuid4(),
                started_monotonic=self.pending[0][0],
                last_seen_monotonic=timestamp,
                started_utc=self.pending[0][1],
                state=EventState.ACTIVE,
            )
            self.state = EventState.ACTIVE
            for seen_at, _, detection in self.pending:
                self._record(seen_at, detection)
            self.pending.clear()
            return self.current

        elapsed = max(0.0, timestamp - self.current.last_seen_monotonic)
        self.current.last_seen_monotonic = timestamp
        self.current.state = EventState.ACTIVE
        self.state = EventState.ACTIVE
        self.current.ended_utc = None
        self._record(timestamp, best, dwell_increment=elapsed)
        return self.current

    def _record(self, timestamp: float, detection: Detection, dwell_increment: float = 0) -> None:
        assert self.current is not None
        self.current.animal = detection.class_name
        x1, y1, x2, y2 = detection.bbox
        foot = ((x1 + x2) / 2, y2)
        in_zone = bool(self.zone) and point_in_polygon(foot, self.zone)
        if in_zone:
            self.current.zone_dwell_seconds += dwell_increment
        if self.current.zone_dwell_seconds >= self.suspicious_dwell_seconds:
            self.current.rule_label = Label.SUSPICIOUS
        elif self.current.rule_label == Label.UNKNOWN:
            self.current.rule_label = Label.WALKING
        self.current.max_confidence = max(self.current.max_confidence, detection.confidence)
        self.current.detections.append(
            {
                "at_monotonic": timestamp,
                "bbox": list(detection.bbox),
                "confidence": detection.confidence,
            }
        )

    def _missing(self, timestamp: float, utc: str) -> Visit | None:
        self.pending.clear()
        if self.current is None:
            self.state = EventState.IDLE
            return None
        missing_for = timestamp - self.current.last_seen_monotonic
        if missing_for < self.disappearance_seconds:
            self.current.state = EventState.POST_ROLL
            self.state = EventState.POST_ROLL
            return self.current
        self.current.state = EventState.ACTIVE
        self.current.ended_utc = utc
        completed = self.current
        self.completed.append(completed)
        self.current = None
        self.state = EventState.IDLE
        return completed
