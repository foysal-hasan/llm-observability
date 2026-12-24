"""What is kept about traces: evaluations of them, alerts and the state of the background scan."""

from __future__ import annotations

from collections.abc import Mapping, Sequence
from dataclasses import dataclass, field
from datetime import datetime
from decimal import Decimal
from enum import StrEnum
from typing import Any
from uuid import UUID


class Work(StrEnum):
    WORKING = "working"
    DONE = "done"
    FAILED = "failed"


@dataclass(frozen=True)
class TraceInfo:
    id: str
    ts: datetime
    feature: str
    model: str
    prompt_version: str
    status: str
    failed_checks: int
    latency_ms: float
    cost_usd: Decimal | None
    input: str


@dataclass(frozen=True)
class Judgement:
    id: UUID
    trace_id: str
    sample_id: UUID | None
    status: Work
    criterion: str
    passed: bool | None
    quote: str
    reason: str
    problem: str
    created_by: str
    created_at: datetime


@dataclass(frozen=True)
class Replay:
    id: UUID
    trace_id: str
    status: Work
    problem: str
    system: str
    model: str
    output: str
    latency_ms: float | None
    checks: Mapping[str, str]
    fixed: Sequence[str]
    broken: Sequence[str]
    diff: Sequence[Mapping[str, str]]
    created_by: str
    created_at: datetime


@dataclass(frozen=True)
class Trace(TraceInfo):
    session_id: str
    system: str
    output: str
    error: str
    stop_reason: str
    expects: str
    input_tokens: int
    output_tokens: int
    cache_read_input_tokens: int
    cache_creation_input_tokens: int
    metadata: Mapping[str, Any]
    cost_note: str
    checks: Mapping[str, str]
    human_good: bool | None
    human_note: str
    human_by: str | None
    judgements: Sequence[Judgement] = field(default_factory=list)
    replays: Sequence[Replay] = field(default_factory=list)

    @property
    def characters(self) -> int:
        return len(self.system) + len(self.input) + len(self.output)


@dataclass(frozen=True)
class Alert:
    id: UUID
    feature: str
    metric: str
    message: str
    status: str
    first_seen: datetime
    last_seen: datetime
    acknowledged_by: str | None


@dataclass(frozen=True)
class Scan:
    status: Work | None  # None before the first scan.
    run: int
    error: str | None
    finished_at: datetime | None
    features: Sequence[Mapping[str, Any]]
