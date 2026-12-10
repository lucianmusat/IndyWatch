"""Tests for the inference service that do not require NCNN or a model file.

In the dev/test environment ncnn is not installed, so the detector fails to
load and the service must report 503 cleanly instead of crashing. When a
detector does load (e.g. on the Pi) the availability tests skip themselves.
"""

import logging

import pytest
from fastapi.testclient import TestClient

import services.inference.app as inference
from services.inference.app import iou


@pytest.fixture()
def client():
    with TestClient(inference.app) as client:
        yield client


def test_health_reports_process_up(client) -> None:
    assert client.get("/health").json() == {"status": "ok"}


def test_unavailable_detector_reports_503(client) -> None:
    if inference.detector is not None:
        pytest.skip("detector loaded; nothing unavailable to test")
    assert inference.load_error, "detector is None but no load error was recorded"
    assert client.get("/ready").status_code == 503
    response = client.post(
        "/v1/detect", files={"image": ("frame.jpg", b"not a jpeg", "image/jpeg")}
    )
    assert response.status_code == 503
    body = client.get("/v1/models").json()
    assert body["ready"] is False
    assert body["error"] == inference.load_error
    assert "indywatch_detector_ready 0" in client.get("/metrics").text


@pytest.mark.parametrize(
    ("a", "b", "expected"),
    [
        ((0, 0, 2, 2), (0, 0, 2, 2), 1.0),
        ((0, 0, 1, 1), (2, 2, 3, 3), 0.0),
        ((0, 0, 2, 2), (1, 1, 3, 3), 1 / 7),
        ((0, 0, 1, 1), (0.5, 0, 1.5, 1), 1 / 3),
    ],
)
def test_iou(a, b, expected) -> None:
    assert iou(a, b) == pytest.approx(expected)


def test_config_value_used_when_no_legacy_env(monkeypatch) -> None:
    monkeypatch.delenv("MODEL_INPUT_SIZE", raising=False)
    assert inference._config_or_legacy_env("MODEL_INPUT_SIZE", "input_size", 416, int) == 416


def test_legacy_env_override_is_honored_with_warning(monkeypatch, caplog) -> None:
    monkeypatch.setenv("MODEL_INPUT_SIZE", "640")
    with caplog.at_level(logging.WARNING, logger="indywatch.inference"):
        assert inference._config_or_legacy_env("MODEL_INPUT_SIZE", "input_size", 416, int) == 640
    assert "deprecated" in caplog.text


def test_invalid_legacy_env_falls_back_to_config(monkeypatch, caplog) -> None:
    monkeypatch.setenv("DETECTION_THRESHOLD", "banana")
    with caplog.at_level(logging.WARNING, logger="indywatch.inference"):
        assert (
            inference._config_or_legacy_env("DETECTION_THRESHOLD", "confidence", 0.4, float) == 0.4
        )
    assert "ignoring invalid" in caplog.text
