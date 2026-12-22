from pathlib import Path

import pytest
from pydantic import ValidationError

from shared.indywatch.config import CAPTURE_SEGMENT_SECONDS, AppConfig

PROJECT_ROOT = Path(__file__).resolve().parents[1]


def test_default_config_uses_measured_capture_settings() -> None:
    settings = AppConfig()
    assert settings.camera.pixel_format == "MJPG"
    assert settings.inference.active_fps == 3
    assert settings.ui.max_viewers == 2


def test_example_settings_file_still_loads() -> None:
    """Drift check: the shipped example must remain a valid config file."""
    settings = AppConfig.load(PROJECT_ROOT / "settings.example.yaml")
    assert settings.camera.pixel_format == "MJPG"
    assert settings.recording.retention_days == 30


def test_missing_config_file_falls_back_to_defaults(tmp_path: Path) -> None:
    settings = AppConfig.load(tmp_path / "does-not-exist.yaml")
    assert settings.inference.confidence == 0.5  # schema default; the example file ships 0.4


def test_capture_segment_constant_is_shared() -> None:
    # The monitor segments capture with this value and the worker groups
    # segments by it; a single constant keeps the two services in agreement.
    assert CAPTURE_SEGMENT_SECONDS == 0.2


def test_post_roll_seconds_key_remains_accepted() -> None:
    # Deployed settings files (and PLAN.md) still carry this key. The schema
    # is strict, so removing it once made monitor/inference/worker crash-loop
    # against the Pi's existing settings.yaml; keep accepting it.
    settings = AppConfig.model_validate({"recording": {"post_roll_seconds": 5}})
    assert settings.recording.post_roll_seconds == 5


def test_storage_floor_must_be_less_than_quota() -> None:
    with pytest.raises(ValidationError):
        AppConfig.model_validate({"recording": {"max_storage_gb": 5, "min_free_gb": 5}})


def test_unknown_configuration_keys_are_rejected() -> None:
    with pytest.raises(ValidationError):
        AppConfig.model_validate({"camera": {"fps": 15, "unexpected": True}})


def test_settings_without_new_keys_keep_working(tmp_path: Path) -> None:
    # A settings.yaml written before target_classes/model_dir/camera.id
    # existed must keep loading: missing keys fall back to defaults.
    path = tmp_path / "settings.yaml"
    path.write_text(
        "camera:\n  device: /dev/video0\ninference:\n  confidence: 0.4\n", encoding="utf-8"
    )
    settings = AppConfig.load(path)
    assert settings.inference.target_classes == ["cat", "dog"]
    assert settings.inference.model_dir == "/models/active"
    assert settings.camera.id == "hallway"
    assert settings.camera.name == "Camera"


def test_example_settings_carry_the_new_customization_keys() -> None:
    settings = AppConfig.load(PROJECT_ROOT / "settings.example.yaml")
    assert settings.inference.target_classes == ["cat", "dog"]
    assert settings.camera.id == "hallway"


def test_target_classes_are_normalized_and_cannot_be_empty() -> None:
    settings = AppConfig.model_validate({"inference": {"target_classes": [" Cat ", "cat", ""]}})
    assert settings.inference.target_classes == ["cat"]
    with pytest.raises(ValidationError):
        AppConfig.model_validate({"inference": {"target_classes": []}})
    with pytest.raises(ValidationError):
        AppConfig.model_validate({"inference": {"target_classes": ["  "]}})
