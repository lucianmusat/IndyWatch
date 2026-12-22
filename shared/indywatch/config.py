from __future__ import annotations

import os
from pathlib import Path
from typing import Any, Literal

import yaml
from pydantic import BaseModel, ConfigDict, Field, field_validator, model_validator


# The monitor writes capture segments of this length and the worker groups them
# into clips. Both services import this instead of hardcoding their own copy.
CAPTURE_SEGMENT_SECONDS: float = 0.2


class StrictConfig(BaseModel):
    model_config = ConfigDict(extra="forbid")


class CameraConfig(StrictConfig):
    # Existing installs keep "hallway" so previously saved zones keep matching.
    id: str = "hallway"
    # Display label used across the dashboard and alert emails.
    name: str = "Camera"
    device: str = "/dev/video0"
    width: int = Field(default=1920, ge=320, le=2560)
    height: int = Field(default=1080, ge=240, le=1440)
    fps: int = Field(default=15, ge=1, le=30)
    pixel_format: Literal["MJPG", "YUYV"] = "MJPG"


class InferenceConfig(StrictConfig):
    backend: Literal["ncnn"] = "ncnn"
    # Directory inside the container that holds model.ncnn.param/.bin and the
    # optional metadata.json. The MODEL_DIR environment variable overrides it.
    model_dir: str = "/models/active"
    input_size: int = Field(default=320, ge=160, le=1024)
    idle_fps: float = Field(default=1, ge=0.1, le=5)
    active_fps: float = Field(default=3, ge=1, le=10)
    threads: int = Field(default=2, ge=1, le=4)
    # Minimum confidence for a detection to count as a pet: gates both the
    # inference service's cutoff and the visit tracker's confirmation logic.
    confidence: float = Field(default=0.5, ge=0.05, le=0.99)
    timeout_seconds: float = Field(default=2, ge=0.1, le=30)
    # COCO class names to detect (e.g. cat, dog, bird, horse). At least one
    # must exist in the model's class metadata or inference refuses to start.
    target_classes: list[str] = Field(default_factory=lambda: ["cat", "dog"])

    @field_validator("target_classes")
    @classmethod
    def validate_target_classes(cls, values: list[str]) -> list[str]:
        cleaned = list(dict.fromkeys(value.strip().lower() for value in values if value.strip()))
        if not cleaned:
            raise ValueError("inference.target_classes must list at least one class name")
        return cleaned


class RecordingConfig(StrictConfig):
    pre_roll_seconds: int = Field(default=5, ge=0, le=30)
    # Accepted for settings-file compatibility: deployed settings.yaml files
    # (and PLAN.md) carry this key even though no service reads it yet. The
    # schema is strict, so dropping it bricks every container that mounts them.
    post_roll_seconds: int = Field(default=5, ge=0, le=60)
    disappearance_seconds: int = Field(default=5, ge=1, le=30)
    max_clip_seconds: int = Field(default=120, ge=10, le=600)
    retention_days: int = Field(default=30, ge=1, le=3650)
    max_storage_gb: int = Field(default=45, ge=1, le=10000)
    min_free_gb: int = Field(default=5, ge=1, le=1000)

    @model_validator(mode="after")
    def storage_floor_is_smaller_than_quota(self) -> RecordingConfig:
        if self.min_free_gb >= self.max_storage_gb:
            raise ValueError("recording.min_free_gb must be smaller than max_storage_gb")
        return self


class BehaviourConfig(StrictConfig):
    suspicious_dwell_seconds: int = Field(default=5, ge=1, le=120)
    # `provider` and `evidence_frames` are reserved for the planned VLM/
    # classifier stage (PLAN.md stage B); only the rule-based labeler runs today.
    provider: Literal["disabled", "http", "ollama"] = "disabled"
    evidence_frames: int = Field(default=8, ge=1, le=24)


class NotificationConfig(StrictConfig):
    # Only `suspicious` (email alerts from the worker) is implemented so far;
    # the remaining flags are reserved for later notification stages (PLAN.md).
    suspicious: bool = True
    all_visits: bool = False
    daily_summary: bool = False
    camera_offline: bool = True
    offline_grace_seconds: int = Field(default=60, ge=10, le=3600)
    max_attempts: int = Field(default=5, ge=1, le=20)


class UIConfig(StrictConfig):
    timezone: str = "Europe/Amsterdam"
    preview_fps: int = Field(default=5, ge=1, le=10)
    max_viewers: int = Field(default=2, ge=1, le=2)


class AppConfig(StrictConfig):
    camera: CameraConfig = Field(default_factory=CameraConfig)
    inference: InferenceConfig = Field(default_factory=InferenceConfig)
    recording: RecordingConfig = Field(default_factory=RecordingConfig)
    behaviour: BehaviourConfig = Field(default_factory=BehaviourConfig)
    notifications: NotificationConfig = Field(default_factory=NotificationConfig)
    ui: UIConfig = Field(default_factory=UIConfig)

    @classmethod
    def load(cls, path: str | Path | None = None) -> AppConfig:
        config_path = Path(path or os.environ.get("INDYWATCH_CONFIG", "/data/config/settings.yaml"))
        if not config_path.exists():
            return cls()
        with config_path.open("r", encoding="utf-8") as source:
            values: Any = yaml.safe_load(source) or {}
        return cls.model_validate(values)
