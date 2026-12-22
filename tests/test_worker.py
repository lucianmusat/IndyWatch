"""Tests for the worker's spool gating, alert markers and tombstone sweeps.

The worker reads env/config at import time, but ``process_spool`` and its
helpers resolve module globals at call time, so the tests monkeypatch those
globals against a temporary event tree.
"""

import json
import os
import time
from pathlib import Path
from typing import Any

import pytest

import services.worker.main as worker


@pytest.fixture()
def spool(tmp_path: Path, monkeypatch: pytest.MonkeyPatch):
    events_root = tmp_path / "events"
    markers = tmp_path / ".deleted-events"
    markers.mkdir()
    monkeypatch.setattr(worker, "EVENTS_DIR", events_root)
    monkeypatch.setattr(worker, "DELETED_MARKERS_DIR", markers)
    monkeypatch.setattr(worker, "SYNCED", {})
    # Pretend a full re-sync just happened so gating, not re-sync timing,
    # drives the assertions below.
    monkeypatch.setattr(worker, "last_full_resync", time.time())
    synced: list[str] = []
    alerts: list[str] = []

    async def fake_sync(manifest: dict[str, Any]) -> bool:
        synced.append(str(manifest["id"]))
        return True

    def fake_alert(manifest: dict[str, Any], path: Path) -> bool:
        alerts.append(str(manifest["id"]))
        return True

    async def fake_retention() -> None:
        return None

    monkeypatch.setattr(worker, "sync_event", fake_sync)
    monkeypatch.setattr(worker, "send_alert", fake_alert)
    monkeypatch.setattr(worker, "enforce_retention", fake_retention)
    return events_root, synced, alerts


def make_event(root: Path, name: str, **overrides: Any) -> Path:
    directory = root / "2026" / "12" / "08" / name
    directory.mkdir(parents=True, exist_ok=True)
    manifest: dict[str, Any] = {
        "id": name,
        "status": "complete",
        "rule_label": "walking",
        "started_at": "2026-12-08T10:00:00+00:00",
        "ended_at": "2026-12-08T10:00:30+00:00",
        "max_confidence": 0.6,
        "media": [],
    }
    manifest.update(overrides)
    path = directory / "event.json"
    path.write_text(json.dumps(manifest), encoding="utf-8")
    return path


async def test_new_manifest_syncs_once(spool) -> None:
    root, synced, _ = spool
    make_event(root, "event-a")
    await worker.process_spool()
    assert synced == ["event-a"]


async def test_unchanged_manifest_is_not_resynced(spool) -> None:
    root, synced, _ = spool
    make_event(root, "event-a")
    await worker.process_spool()
    await worker.process_spool()
    assert synced == ["event-a"]


async def test_changed_manifest_is_resynced(spool) -> None:
    root, synced, _ = spool
    path = make_event(root, "event-a")
    await worker.process_spool()
    manifest = json.loads(path.read_text(encoding="utf-8"))
    manifest["note"] = "changed"  # changes both content and file size
    path.write_text(json.dumps(manifest), encoding="utf-8")
    await worker.process_spool()
    assert synced == ["event-a", "event-a"]


async def test_failed_sync_is_retried_next_pass(spool, monkeypatch) -> None:
    root, _, _ = spool
    make_event(root, "event-a")
    attempts = 0

    async def flaky_sync(manifest: dict[str, Any]) -> bool:
        nonlocal attempts
        attempts += 1
        return attempts > 1  # first sync fails, second succeeds

    monkeypatch.setattr(worker, "sync_event", flaky_sync)
    await worker.process_spool()
    assert worker.SYNCED == {}, "failed sync must not be recorded as synced"
    await worker.process_spool()
    assert len(worker.SYNCED) == 1


async def test_stale_sync_entries_are_pruned(spool) -> None:
    root, _, _ = spool
    path = make_event(root, "event-a")
    await worker.process_spool()
    assert str(path) in worker.SYNCED
    path.unlink()
    await worker.process_spool()
    assert worker.SYNCED == {}


async def test_alert_sent_once_per_suspicious_event(spool) -> None:
    root, _, alerts = spool
    suspicious = make_event(root, "event-s", rule_label="suspicious")
    make_event(root, "event-w")  # walking events are never alerted
    await worker.process_spool()
    assert alerts == ["event-s"]
    (suspicious.parent / "notification-suspicious.sent").write_text("sent\n", encoding="utf-8")
    await worker.process_spool()
    assert alerts == ["event-s"]


async def test_sweep_removes_only_old_tombstones(tmp_path: Path, monkeypatch) -> None:
    markers = tmp_path / ".deleted-events"
    markers.mkdir()
    old = markers / "old.deleted"
    old.write_text("deleted\n", encoding="utf-8")
    old_time = time.time() - 40 * 86400
    os.utime(old, (old_time, old_time))
    fresh = markers / "fresh.deleted"
    fresh.write_text("deleted\n", encoding="utf-8")
    monkeypatch.setattr(worker, "DELETED_MARKERS_DIR", markers)
    await worker.sweep_deleted_markers(time.time() - 30 * 86400)
    assert not old.exists()
    assert fresh.exists()


def test_legacy_env_override_warns_and_falls_back(monkeypatch, caplog) -> None:
    import logging

    monkeypatch.setenv("RETENTION_DAYS", "14")
    with caplog.at_level(logging.WARNING, logger="indywatch.worker"):
        assert worker._setting_from_env_or_config("RETENTION_DAYS", "retention_days", 30) == 14
    assert "deprecated" in caplog.text
    monkeypatch.setenv("RETENTION_DAYS", "banana")
    with caplog.at_level(logging.WARNING, logger="indywatch.worker"):
        assert worker._setting_from_env_or_config("RETENTION_DAYS", "retention_days", 30) == 30
    assert "ignoring invalid" in caplog.text
    monkeypatch.delenv("RETENTION_DAYS")
    assert worker._setting_from_env_or_config("RETENTION_DAYS", "retention_days", 30) == 30
