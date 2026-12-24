"""Compares the last day of each feature with the week before, in the background, and keeps the alerts."""

from __future__ import annotations

import asyncio
from datetime import UTC, datetime, timedelta
from uuid import UUID

from foundation.domain.errors import Conflict, NotFound
from products.llm_observability.domain.drift import TESTS_PER_FEATURE, DriftRules, FeatureDrift, compare
from products.llm_observability.domain.records import Alert, Scan, Work

from .ports import Unit, Units

SCAN_JOB = "llm_observability.scan"
RECENT, BASELINE = timedelta(hours=24), timedelta(days=7)
MAX_FEATURES = 200
SAMPLE = 5_000  # Calls of each window that are compared. More would not change a result.


async def start_scan(unit: Unit, org_id: UUID) -> bool:
    run = await unit.store.start_scan()
    if run is None:
        return False
    await unit.jobs.add(SCAN_JOB, {"run": run}, org_id)
    return True


class Scanning:
    def __init__(self, units: Units, rules: DriftRules):
        self._units, self._rules = units, rules

    async def start(self, org_id: UUID) -> Scan:
        async with self._units(org_id) as unit:
            if not await unit.store.features(1):
                raise Conflict("There are no traces to compare yet.")
            if not await start_scan(unit, org_id):
                raise Conflict("A scan is running already.")
            return await unit.store.scan()

    async def last(self, org_id: UUID) -> Scan:
        async with self._units(org_id) as unit:
            return await unit.store.scan()

    async def run(self, org_id: UUID, run: int) -> None:
        end = datetime.now(UTC)
        cut = end - RECENT
        async with self._units(org_id) as unit:
            scan = await unit.store.scan()
            if scan.run != run or scan.status is not Work.WORKING:
                return
            counts = await unit.store.call_counts(cut - BASELINE, cut, end, MAX_FEATURES)
        report = [
            await self._compare(org_id, feature, calls, cut, end, TESTS_PER_FEATURE * len(counts))
            for feature, calls in sorted(counts.items())
        ]
        async with self._units(org_id) as unit:
            if await unit.store.finish_scan(run, report):
                quiet = [f.feature for f in report if f.recent_calls < self._rules.min_samples]
                await unit.store.sync_alerts([f for feature in report for f in feature.findings], quiet)

    async def _compare(
        self, org_id: UUID, feature: str, calls: tuple[int, int], cut: datetime, end: datetime, tests: int
    ) -> FeatureDrift:
        async with self._units(org_id) as unit:
            before = await unit.store.window(feature, cut - BASELINE, cut, calls[0], SAMPLE)
            after = await unit.store.window(feature, cut, end, calls[1], SAMPLE)
        return await asyncio.to_thread(compare, feature, before, after, self._rules, tests)

    async def give_up(self, org_id: UUID, run: int) -> None:
        async with self._units(org_id) as unit:
            await unit.store.fail_scan(run, "The app failed while comparing the calls.")

    async def alerts(self, org_id: UUID, active: bool | None, before: UUID | None, limit: int) -> list[Alert]:
        async with self._units(org_id) as unit:
            return await unit.store.alerts(active, before, limit)

    async def acknowledge(self, org_id: UUID, alert_id: UUID, actor: str) -> Alert:
        async with self._units(org_id) as unit:
            changed = await unit.store.acknowledge(alert_id, actor)
            alert = await unit.store.alert(alert_id)
        if alert is None:
            raise NotFound("There is no such alert.")
        if not changed:
            raise Conflict(f"This alert is not open any more. It is {alert.status}.")
        return alert
