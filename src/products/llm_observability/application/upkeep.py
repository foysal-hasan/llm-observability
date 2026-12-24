"""Runs every hour for each customer that has traces: deletes what is older than the plan keeps, and
starts a scan. Each run queues the next one."""

from __future__ import annotations

from uuid import UUID

from .ports import Units
from .scanning import start_scan
from .storage import UPKEEP_JOB, UPKEEP_SECONDS, keep_since

DELETE_BATCH = 2_000


class Upkeep:
    def __init__(self, units: Units):
        self._units = units

    async def run(self, org_id: UUID, run: int) -> None:
        async with self._units(org_id) as unit:
            oldest = await keep_since(unit)
        deleted = DELETE_BATCH
        while deleted == DELETE_BATCH:  # Small transactions, so sending traces never waits long.
            async with self._units(org_id) as unit:
                deleted = await unit.store.delete_older(oldest, DELETE_BATCH)
        await self.queue_next(org_id, run)

    async def queue_next(self, org_id: UUID, run: int) -> None:
        async with self._units(org_id) as unit:
            if await unit.store.close_empty_project() or not await unit.store.next_upkeep(run):
                return
            await unit.jobs.add(UPKEEP_JOB, {"run": run + 1}, org_id, delay_seconds=UPKEEP_SECONDS)
            await start_scan(unit, org_id)
