"""Receiving traces, finding them again, and the numbers of the dashboard."""

from __future__ import annotations

import asyncio
from collections.abc import Sequence
from dataclasses import dataclass
from datetime import UTC, datetime
from uuid import UUID

from foundation.domain.errors import NotFound
from products.llm_observability.domain.demo import DEMO_BYTES, demo_traces
from products.llm_observability.domain.intake import prepare
from products.llm_observability.domain.metrics import Overview, Period
from products.llm_observability.domain.pricing import PriceTable
from products.llm_observability.domain.records import Trace, TraceInfo
from products.llm_observability.domain.redaction import redact
from products.llm_observability.domain.traces import NewTrace

from .ports import Search, Units
from .storage import check_room, find_trace, keep_since, open_project

DEMO_JOB = "llm_observability.demo"
MAX_FEATURES = 200
BATCH = 1_000
NOT_FOUND = "There is no such trace."


@dataclass(frozen=True)
class Ingested:
    accepted: int
    duplicates: int
    expired: int


class Traces:
    def __init__(self, units: Units, prices: PriceTable):
        self._units, self._prices = units, prices

    async def ingest(self, org_id: UUID, traces: Sequence[NewTrace]) -> Ingested:
        """Safe to repeat. Texts are masked here, before anything is stored, so this part cannot be a job."""
        rows = await asyncio.to_thread(lambda: [prepare(t, self._prices) for t in traces])
        async with self._units(org_id) as unit:
            oldest = await keep_since(unit)
            kept = [r for r in rows if r["ts"] >= oldest]
            await open_project(unit, org_id)
            new = await unit.store.add_traces(kept) if kept else 0
            await check_room(unit, 0)
        return Ingested(new, len(kept) - new, len(rows) - len(kept))

    async def get(self, org_id: UUID, trace_id: str) -> Trace:
        async with self._units(org_id) as unit:
            return await find_trace(unit, trace_id)

    async def search(self, org_id: UUID, search: Search, limit: int) -> list[TraceInfo]:
        async with self._units(org_id) as unit:
            return await unit.store.search(search, limit)

    async def features(self, org_id: UUID) -> list[str]:
        async with self._units(org_id) as unit:
            return await unit.store.features(MAX_FEATURES)

    async def give_feedback(self, org_id: UUID, trace_id: str, good: bool, note: str | None, actor: str) -> Trace:
        async with self._units(org_id) as unit:
            if not await unit.store.set_feedback(trace_id, good, redact(note) if note is not None else None, actor):
                raise NotFound(NOT_FOUND)
            return await find_trace(unit, trace_id)

    async def delete(self, org_id: UUID, trace_id: str) -> None:
        async with self._units(org_id) as unit:
            if not await unit.store.delete_trace(trace_id):
                raise NotFound(NOT_FOUND)

    async def overview(self, org_id: UUID, hours: int, feature: str | None) -> Overview:
        period = Period(datetime.now(UTC), hours)
        async with self._units(org_id) as unit:
            current = await unit.store.totals(period, feature)
            previous = await unit.store.previous(period, feature)
        return Overview(period, current, previous)

    async def request_demo(self, org_id: UUID) -> None:
        async with self._units(org_id) as unit:
            await open_project(unit, org_id)
            await check_room(unit, DEMO_BYTES)
            await unit.jobs.add(DEMO_JOB, {}, org_id)

    async def load_demo(self, org_id: UUID) -> None:
        traces = await asyncio.to_thread(demo_traces, datetime.now(UTC))
        for start in range(0, len(traces), BATCH):
            await self.ingest(org_id, traces[start : start + BATCH])

    async def delete_demo(self, org_id: UUID) -> None:
        async with self._units(org_id) as unit:
            await unit.store.delete_demo()
