"""One logged model call: the shape customers send, and what is kept of it."""

from __future__ import annotations

import re
from datetime import UTC, datetime, timedelta
from typing import Annotated, Any, Literal

from pydantic import BaseModel, BeforeValidator, Field, field_validator

UNSTORABLE = re.compile("[\x00\ud800-\udfff]")
EARLIEST = datetime(2000, 1, 1, tzinfo=UTC)
CLOCK_ERROR = timedelta(days=1)
STORAGE_ITEM_BYTES = 100_000  # What one of the plan's storage items holds.
ROW_BYTES = 1_000  # Counted for each trace on top of its texts.
RETENTION_DAYS = {"free": 14, "team": 30, "business": 90}


def storable(value: Any) -> Any:
    """Logs may hold characters that Postgres cannot store. One of them must not reject a whole batch."""
    return UNSTORABLE.sub("\N{REPLACEMENT CHARACTER}", value) if isinstance(value, str) else value


Text = Annotated[str, BeforeValidator(storable)]
Label = Annotated[Text, Field(max_length=100)]
Body = Annotated[Text, Field(max_length=400_000)]
Tokens = Annotated[int, Field(ge=0, le=100_000_000)]
MetadataValue = (
    Annotated[Text, Field(max_length=2_000)]
    | bool
    | Annotated[int, Field(ge=-(2**53), le=2**53)]
    | Annotated[float, Field(allow_inf_nan=False)]
)


class NewTrace(BaseModel):
    id: str = Field(
        min_length=1, max_length=100, pattern=r"^\w[\w.:-]*$",
        description="Unique id from your app; sending it twice is safe",
    )
    ts: datetime = Field(default_factory=lambda: datetime.now(UTC), description="When the call started")
    feature: Label = Field(min_length=1)
    model: Label = Field(min_length=1)
    prompt_version: Label = ""
    session_id: Label = ""
    system: Body = ""
    input: Body = ""
    output: Body = ""
    input_tokens: Tokens = Field(default=0, description="Without the tokens read from or written to the cache")
    output_tokens: Tokens = 0
    cache_read_input_tokens: Tokens = 0
    cache_creation_input_tokens: Tokens = 0
    latency_ms: float = Field(ge=0, le=86_400_000, allow_inf_nan=False)
    status: Literal["ok", "error"] = "ok"
    error: Annotated[Text, Field(max_length=10_000)] = ""
    stop_reason: Annotated[Text, Field(max_length=50)] = ""
    expects: Literal["text", "json"] = "text"
    metadata: dict[Label, MetadataValue] = Field(default={}, max_length=50)

    @field_validator("ts")
    @classmethod
    def in_range(cls, value: datetime) -> datetime:
        value = value.replace(tzinfo=UTC) if value.tzinfo is None else value
        if not EARLIEST <= value <= datetime.now(UTC) + CLOCK_ERROR:
            raise ValueError("The time must be after 1999 and not in the future")
        return value.astimezone(UTC)

    @property
    def prompt_tokens(self) -> int:
        return self.input_tokens + self.cache_read_input_tokens + self.cache_creation_input_tokens


def storage_limit(storage_items: int) -> int:
    return storage_items * STORAGE_ITEM_BYTES
