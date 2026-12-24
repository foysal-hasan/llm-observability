"""Request and response shapes."""

from __future__ import annotations

from datetime import datetime
from decimal import Decimal
from typing import Annotated, Literal
from uuid import UUID

from pydantic import BaseModel, ConfigDict, Field

from products.llm_observability.domain.evaluation import DEFAULT_CRITERION
from products.llm_observability.domain.metrics import Overview, Stats
from products.llm_observability.domain.records import Work
from products.llm_observability.domain.traces import NewTrace, Text

Criterion = Annotated[Text, Field(min_length=5, max_length=2_000)]


class FromObject(BaseModel):
    model_config = ConfigDict(from_attributes=True)


class Batch(BaseModel):
    traces: list[NewTrace] = Field(min_length=1, max_length=1_000)


class IngestedOut(FromObject):
    accepted: int
    duplicates: int = Field(description="Ids that were stored before; they are left as they are")
    expired: int = Field(description="Older than your plan keeps, so not stored")


class StatsOut(FromObject):
    calls: int
    errors: int
    error_rate: float | None
    failed_checks: int
    check_failure_rate: float | None = Field(description="Share of successful calls that failed a quality check")
    cost_usd: Decimal = Field(description="For calls with a known price")
    unpriced: int
    p50_ms: float | None
    p95_ms: float | None
    p99_ms: float | None
    tokens: int


class NamedStats(StatsOut):
    name: str

    @classmethod
    def of(cls, name: str, stats: Stats) -> NamedStats:
        return cls(name=name, **StatsOut.model_validate(stats).model_dump())


class StepStats(StatsOut):
    start: datetime

    @classmethod
    def of(cls, start: datetime, stats: Stats) -> StepStats:
        return cls(start=start, **StatsOut.model_validate(stats).model_dump())


class OverviewOut(BaseModel):
    hours: int
    step_hours: int
    total: StatsOut
    previous: StatsOut = Field(description="The period of the same length before this one")
    series: list[StepStats]
    features: list[NamedStats]
    models: list[NamedStats]

    @classmethod
    def of(cls, overview: Overview) -> OverviewOut:
        period, current = overview.period, overview.current
        return cls(
            hours=period.hours, step_hours=period.step_hours, total=StatsOut.model_validate(current.total),
            previous=StatsOut.model_validate(overview.previous),
            series=[StepStats.of(s, current.by_step.get(i, Stats())) for i, s in enumerate(period.steps)],
            features=[NamedStats.of(*f) for f in current.by_feature],
            models=[NamedStats.of(*m) for m in current.by_model],
        )


class TraceInfoOut(FromObject):
    id: str
    ts: datetime
    feature: str
    model: str
    prompt_version: str
    status: str
    failed_checks: int
    latency_ms: float
    cost_usd: Decimal | None = Field(description="null when a price is not known")
    input: str


class JudgementOut(FromObject):
    id: UUID
    trace_id: str
    status: Work
    criterion: str
    passed: bool | None = Field(description="null when the verdict failed verification, or there is none")
    quote: str
    reason: str
    problem: str
    created_by: str
    created_at: datetime


class DiffPart(BaseModel):
    op: Literal["same", "removed", "added"]
    text: str


class ReplayOut(FromObject):
    id: UUID
    status: Work
    problem: str
    system: str
    model: str
    output: str
    latency_ms: float | None
    checks: dict[str, str]
    fixed: list[str]
    broken: list[str]
    diff: list[DiffPart]
    created_by: str
    created_at: datetime


class TraceOut(TraceInfoOut):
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
    metadata: dict[str, str | bool | int | float]
    cost_note: str
    checks: dict[str, str]
    human_good: bool | None
    human_note: str
    human_by: str | None
    judgements: list[JudgementOut] = Field(description="The newest 20")
    replays: list[ReplayOut] = Field(description="The newest 20")


class FeedbackIn(BaseModel):
    good: bool
    note: Annotated[Text, Field(max_length=2_000)] | None = Field(
        default=None, description="Leave it out to keep the note"
    )


class JudgeIn(BaseModel):
    criterion: Criterion = DEFAULT_CRITERION


class SampleIn(JudgeIn):
    feature: Annotated[Text, Field(max_length=100)] | None = None
    hours: int = Field(default=24, ge=1, le=2_160)
    n: int = Field(default=10, ge=1, le=50)


class SampleStartOut(FromObject):
    id: UUID
    available: int
    judged: int


class SampleOut(FromObject):
    id: UUID
    working: int
    judged: int
    rejected: int = Field(description="Verdicts whose quote is not in the output. They do not count")
    failed: int = Field(description="Not judged, because the AI was not available")
    pass_rate: float | None
    results: list[JudgementOut]


class AgreementOut(FromObject):
    n: int
    agreement: float | None
    kappa: float | None = Field(description="Agreement without what chance alone would give")


class ReplayIn(BaseModel):
    system: Annotated[Text, Field(max_length=200_000)] | None = Field(
        default=None, description="Another system prompt to try; leave it out to use the logged one"
    )


class FindingOut(BaseModel):
    metric: str
    message: str
    p_value: float | None


class FeatureDriftOut(BaseModel):
    feature: str
    baseline_calls: int
    recent_calls: int
    findings: list[FindingOut]
    skipped: str


class ScanOut(FromObject):
    status: Work | None
    error: str | None
    finished_at: datetime | None
    features: list[FeatureDriftOut]


class AlertOut(FromObject):
    id: UUID
    feature: str
    metric: str
    message: str
    status: Literal["open", "acknowledged", "resolved"]
    first_seen: datetime
    last_seen: datetime
    acknowledged_by: str | None
