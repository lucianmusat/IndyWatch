from datetime import datetime, timedelta, timezone

from shared.indywatch.domain import EventState, VisitTracker, point_in_polygon
from shared.indywatch.schemas import Detection, Label


def cat(confidence: float = 0.9) -> Detection:
    return Detection.model_validate(
        {"class": "cat", "confidence": confidence, "bbox": [0.2, 0.2, 0.5, 0.8]}
    )


def dog(confidence: float = 0.9) -> Detection:
    return Detection.model_validate(
        {"class": "dog", "confidence": confidence, "bbox": [0.3, 0.3, 0.6, 0.7]}
    )


def test_target_classes_gate_which_detections_count() -> None:
    tracker = VisitTracker(confirmation_frames=1, target_classes=("cat", "dog"))
    tracker.update([dog()], now=0, utc="2026-01-01T00:00:00+00:00")
    assert tracker.current is not None
    assert tracker.current.animal == "dog"

    default_tracker = VisitTracker(confirmation_frames=1)
    default_tracker.update([dog()], now=0, utc="2026-01-01T00:00:00+00:00")
    assert default_tracker.current is None

    other = VisitTracker(confirmation_frames=1, target_classes=("bird",))
    other.update([cat()], now=0, utc="2026-01-01T00:00:00+00:00")
    assert other.current is None


def test_low_confidence_detections_are_ignored() -> None:
    tracker = VisitTracker(confirmation_frames=1, confidence=0.5)
    tracker.update([cat(confidence=0.2)], now=0, utc="2026-01-01T00:00:00+00:00")
    assert tracker.current is None


def test_visit_requires_consecutive_confirmation() -> None:
    tracker = VisitTracker(confirmation_frames=2)
    assert tracker.update([cat()], now=0, utc="2026-01-01T00:00:00+00:00") is None
    visit = tracker.update([cat()], now=1, utc="2026-01-01T00:00:01+00:00")
    assert visit is not None
    assert tracker.current is not None
    assert tracker.state == EventState.ACTIVE


def test_missing_detection_has_grace_then_completes() -> None:
    tracker = VisitTracker(confirmation_frames=1, disappearance_seconds=5)
    tracker.update([cat()], now=0, utc="2026-01-01T00:00:00+00:00")
    assert tracker.update([], now=4, utc="2026-01-01T00:00:04+00:00").state == EventState.POST_ROLL
    completed = tracker.update([], now=6, utc="2026-01-01T00:00:06+00:00")
    assert completed is not None
    assert completed.ended_utc == "2026-01-01T00:00:06+00:00"
    assert tracker.current is None


def test_dwell_rule_is_suspicious_only_after_zone_dwell() -> None:
    tracker = VisitTracker(
        confirmation_frames=1,
        suspicious_dwell_seconds=3,
        zone=[(0.1, 0.1), (0.7, 0.1), (0.7, 0.9), (0.1, 0.9)],
    )
    tracker.update([cat()], now=0, utc="2026-01-01T00:00:00+00:00")
    tracker.update([cat()], now=2, utc="2026-01-01T00:00:02+00:00")
    assert tracker.current.rule_label == Label.WALKING
    tracker.update([cat()], now=4, utc="2026-01-01T00:00:04+00:00")
    assert tracker.current.rule_label == Label.SUSPICIOUS
    assert tracker.current.zone_dwell_seconds == 4


def test_point_in_polygon_handles_inside_and_outside() -> None:
    polygon = [(0.1, 0.1), (0.8, 0.1), (0.8, 0.8), (0.1, 0.8)]
    assert point_in_polygon((0.3, 0.4), polygon)
    assert not point_in_polygon((0.95, 0.5), polygon)


def test_completed_visit_history_is_bounded() -> None:
    # A long-running monitor must not accumulate finished visits without limit.
    tracker = VisitTracker(confirmation_frames=1, disappearance_seconds=1)
    base = datetime(2026, 1, 1, tzinfo=timezone.utc)
    for index in range(70):
        tracker.update(
            [cat()], now=index * 2, utc=(base + timedelta(seconds=index * 2)).isoformat()
        )
        tracker.update(
            [], now=index * 2 + 1, utc=(base + timedelta(seconds=index * 2 + 1)).isoformat()
        )
    assert len(tracker.completed) == 64
    assert tracker.completed[-1].ended_utc is not None
