"""What the use cases share: the lock on a customer's project, and the plan's storage limit."""

from __future__ import annotations

from datetime import UTC, datetime, timedelta
from uuid import UUID

from foundation.domain.errors import LimitReached, NotFound
from foundation.domain.plans import PLANS
from products.llm_observability.domain.records import Trace
from products.llm_observability.domain.traces import RETENTION_DAYS, storage_limit

from .ports import Unit

UPKEEP_JOB = "llm_observability.upkeep"
UPKEEP_SECONDS = 3600


async def open_project(unit: Unit, org_id: UUID) -> None:
    """Lock the customer's project. The first trace also starts its hourly upkeep."""
    if await unit.store.open_project():
        await unit.jobs.add(UPKEEP_JOB, {"run": 0}, org_id, delay_seconds=UPKEEP_SECONDS)


async def check_room(unit: Unit, size: int) -> None:
    """Needs the lock on the project."""
    limit = storage_limit(PLANS[await unit.store.plan()].storage_items)
    if await unit.store.stored_bytes() + size > limit:
        raise LimitReached(f"Your plan stores {limit // 1_000_000} MB of traces. Delete some or upgrade.")


async def grow_trace(unit: Unit, org_id: UUID, trace_id: str, size: int) -> None:
    """Count something that is stored with a trace and deleted with it."""
    await open_project(unit, org_id)
    await check_room(unit, size)
    await unit.store.grow_trace(trace_id, size)


async def find_trace(unit: Unit, trace_id: str) -> Trace:
    trace = await unit.store.trace(trace_id)
    if trace is None:
        raise NotFound("There is no such trace.")
    return trace


async def keep_since(unit: Unit) -> datetime:
    return datetime.now(UTC) - timedelta(days=RETENTION_DAYS[await unit.store.plan()])
