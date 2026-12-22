from __future__ import annotations

from datetime import datetime
from enum import StrEnum
from typing import Literal
from uuid import UUID

from pydantic import BaseModel, ConfigDict, Field


class Label(StrEnum):
    WALKING = "walking"
    STATIONARY = "stationary"
    INVESTIGATING = "investigating"
    SUSPICIOUS = "suspicious"
    SITTING = "sitting"
    LYING = "lying"
    SNIFFING = "sniffing"
    CROUCHING = "crouching"
    GROOMING = "grooming"
    POSSIBLE_URINATION = "possible_urination"
    FALSE_POSITIVE_PERSON = "false_positive_person"
    FALSE_POSITIVE_ROBOT_VACUUM = "false_positive_robot_vacuum"
    FALSE_POSITIVE_OTHER = "false_positive_other"
    UNKNOWN = "unknown"


class Detection(BaseModel):
    model_config = ConfigDict(extra="forbid")
    class_name: str = Field(alias="class")
    confidence: float = Field(ge=0, le=1)
    bbox: tuple[float, float, float, float]


class DetectResponse(BaseModel):
    model: str
    model_version: str
    inference_ms: float = Field(ge=0)
    detections: list[Detection]


class BehaviourAnalysis(BaseModel):
    classification: Label
    observations: list[str] = Field(default_factory=list)
    uncertainty: str = ""
    review_required: bool = True


class EventSummary(BaseModel):
    id: UUID
    started_at: datetime
    ended_at: datetime | None = None
    status: Literal["active", "complete", "interrupted"]
    animal: str | None = None
    rule_label: Label = Label.UNKNOWN
    reviewed_label: Label | None = None
    review_status: Literal["pending", "reviewed", "not_required"] = "pending"
    zone_dwell_ms: int = 0
    max_confidence: float = 0


class ReviewRequest(BaseModel):
    label: Label
    note: str | None = Field(default=None, max_length=2000)
    pet_id: UUID | None = None
