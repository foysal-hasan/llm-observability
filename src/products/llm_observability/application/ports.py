"""Storage the product needs. Each unit of work belongs to one organization."""

from __future__ import annotations

from collections.abc import Mapping, Sequence
from contextlib import AbstractAsyncContextManager
from dataclasses import dataclass
from datetime import datetime
from typing import Any, Protocol
from uuid import UUID

from foundation.application.ports import JobQueue
from products.llm_observability.domain.drift import FeatureDrift, Finding, Window
from products.llm_observability.domain.evaluation import CheckedVerdict, Comparison
from products.llm_observability.domain.metrics import Period, Stats, Totals
from products.llm_observability.domain.records import Alert, Judgement, Replay, Scan, Trace, TraceInfo


@dataclass(frozen=True)
class Search:
    feature: str | None = None
    problem: str | None = None  # "any", "error" or the name of a check
    text: str | None = None
    before: str | None = None


class ObservabilityStore(Protocol):
    async def plan(self) -> str: ...

    # The project row counts what is stored. Every change of traces locks it first.
    async def open_project(self) -> bool:
        """Lock the project. Return True if this call created it."""

    async def stored_bytes(self) -> int: ...

    # Traces
    async def add_traces(self, rows: Sequence[Mapping[str, Any]]) -> int:
        """Skip ids that exist. Return how many were new."""

    async def trace(self, trace_id: str) -> Trace | None: ...
    async def search(self, search: Search, limit: int) -> list[TraceInfo]: ...
    async def features(self, limit: int) -> list[str]: ...
    async def set_feedback(self, trace_id: str, good: bool, note: str | None, actor: str) -> bool: ...
    async def grow_trace(self, trace_id: str, size: int) -> None: ...
    async def delete_trace(self, trace_id: str) -> bool: ...
    async def delete_older(self, than: datetime, limit: int) -> int: ...
    async def delete_demo(self) -> int: ...

    # Numbers
    async def totals(self, period: Period, feature: str | None) -> Totals: ...
    async def previous(self, period: Period, feature: str | None) -> Stats: ...
    async def call_counts(
        self, start: datetime, cut: datetime, end: datetime, limit: int
    ) -> dict[str, tuple[int, int]]:
        """Calls of each feature before and after the cut, for the busiest features."""

    async def window(self, feature: str, start: datetime, end: datetime, calls: int, sample: int) -> Window: ...

    # Judgements and replays
    async def add_judgement(self, trace_id: str, criterion: str, actor: str, sample_id: UUID | None = None) -> UUID: ...
    async def judgement(self, judgement_id: UUID) -> Judgement | None: ...
    async def sample(self, sample_id: UUID) -> list[Judgement]: ...
    async def pick(self, period: Period, feature: str | None, max_size: int, n: int) -> tuple[int, list[str]]:
        """How many successful calls there are, and a random choice of them."""

    async def finish_judgement(self, judgement_id: UUID, verdict: CheckedVerdict) -> bool: ...
    async def fail_judgement(self, judgement_id: UUID, problem: str) -> bool: ...
    async def judged_pairs(self) -> dict[tuple[bool, bool], int]:
        """Counts of (human, judge). The latest valid verdict of a trace counts."""

    async def add_replay(self, trace_id: str, system: str, model: str, actor: str) -> UUID: ...
    async def replay(self, replay_id: UUID) -> Replay | None: ...
    async def finish_replay(self, replay_id: UUID, result: Comparison, latency_ms: float) -> bool: ...
    async def fail_replay(self, replay_id: UUID, problem: str) -> bool: ...

    # Scans and alerts
    async def scan(self) -> Scan: ...
    async def start_scan(self) -> int | None:
        """Return the new run number, or None if a scan is running already."""

    async def finish_scan(self, run: int, report: Sequence[FeatureDrift]) -> bool:
        """Only if this run is still the current one."""

    async def fail_scan(self, run: int, error: str) -> bool: ...
    async def sync_alerts(self, findings: Sequence[Finding], undecided: Sequence[str] = ()) -> None:
        """Open new alerts, refresh active ones and resolve those that stopped. Alerts of `undecided`
        features stay: too few calls say nothing about whether the problem is over."""

    async def alerts(self, active: bool | None, before: UUID | None, limit: int) -> list[Alert]: ...
    async def alert(self, alert_id: UUID) -> Alert | None: ...
    async def acknowledge(self, alert_id: UUID, actor: str) -> bool:
        """Only if the alert is still open."""

    # Hourly upkeep
    async def next_upkeep(self, run: int) -> bool:
        """Move to the next run, only if this one is still the current one."""

    async def close_empty_project(self) -> bool:
        """Forget a project without traces, so that its upkeep stops. The next trace starts it again."""


class Unit(Protocol):
    @property
    def store(self) -> ObservabilityStore: ...
    @property
    def jobs(self) -> JobQueue: ...


class Units(Protocol):
    def __call__(self, org_id: UUID) -> AbstractAsyncContextManager[Unit]: ...
