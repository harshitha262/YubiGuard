"""Request/response schemas for call ingestion (validated at the API boundary)."""
from datetime import datetime, timedelta, timezone
from typing import Literal, Optional

from pydantic import BaseModel, ConfigDict, Field, field_validator, model_validator

MAX_MESSAGES = 2000
MAX_MESSAGE_CHARS = 4000
MAX_TOTAL_CHARS = 200_000
MAX_BATCH = 100
CLOCK_SKEW = timedelta(minutes=5)


class MessageIn(BaseModel):
    model_config = ConfigDict(extra="forbid")
    seq: Optional[int] = Field(default=None, ge=0, le=10_000_000)
    speaker: Literal["agent", "customer"]
    text: str = Field(min_length=1, max_length=MAX_MESSAGE_CHARS)
    timestamp: Optional[datetime] = None

    @field_validator("timestamp")
    @classmethod
    def _tz(cls, v):
        if v is not None:
            if v.tzinfo is None:
                raise ValueError("timestamp must be timezone-aware (ISO-8601 with offset)")
            if v > datetime.now(timezone.utc) + CLOCK_SKEW:
                raise ValueError("timestamp is in the future")
        return v


class CallIn(BaseModel):
    model_config = ConfigDict(extra="forbid")
    external_call_id: str = Field(min_length=1, max_length=128, pattern=r"^[A-Za-z0-9._:-]+$")
    agent_id: Optional[str] = Field(default=None, max_length=128)
    started_at: datetime
    messages: list[MessageIn] = Field(min_length=1, max_length=MAX_MESSAGES)
    metadata: dict[str, str] = Field(default_factory=dict, max_length=20)

    @field_validator("started_at")
    @classmethod
    def _started(cls, v):
        if v.tzinfo is None:
            raise ValueError("started_at must be timezone-aware")
        if v > datetime.now(timezone.utc) + CLOCK_SKEW:
            raise ValueError("started_at is in the future")
        if v < datetime(2000, 1, 1, tzinfo=timezone.utc):
            raise ValueError("started_at implausibly old")
        return v

    @model_validator(mode="after")
    def _shape(self):
        if sum(len(m.text) for m in self.messages) > MAX_TOTAL_CHARS:
            raise ValueError(f"transcript exceeds {MAX_TOTAL_CHARS} characters")
        if not any(m.speaker == "agent" for m in self.messages):
            raise ValueError("transcript has no agent message to audit")
        for m in self.messages:
            if m.timestamp and m.timestamp < self.started_at - timedelta(seconds=5):
                raise ValueError("message timestamp precedes call start")
            if m.timestamp and m.timestamp > self.started_at + timedelta(hours=24):
                raise ValueError("message timestamp more than 24h after call start")
        return self


class BatchIn(BaseModel):
    model_config = ConfigDict(extra="forbid")
    calls: list[dict] = Field(min_length=1, max_length=MAX_BATCH)
