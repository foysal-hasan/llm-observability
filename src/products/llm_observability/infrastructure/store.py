"""Traces in Postgres. Row-level security limits every query to one organization, and every query names it."""

from __future__ import annotations

from collections.abc import AsyncIterator, Mapping, Sequence
from contextlib import asynccontextmanager
from dataclasses import asdict, dataclass
from datetime import datetime, timedelta
from typing import Any
from uuid import UUID

from psycopg.types.json import Jsonb

from foundation.infrastructure.database import Database, Row
from foundation.infrastructure.jobs import PostgresJobs
from foundation.infrastructure.organization_store import OrganizationStore
from products.llm_observability.application.ports import Search
from products.llm_observability.domain.demo import DEMO_PREFIX
from products.llm_observability.domain.drift import FeatureDrift, Finding, Window
from products.llm_observability.domain.evaluation import CheckedVerdict, Comparison
from products.llm_observability.domain.metrics import Period, Stats, Totals
from products.llm_observability.domain.records import Alert, Judgement, Replay, Scan, Trace, TraceInfo, Work

SEARCHED = 5_000  # How many traces one text search reads.
GROUPS = 50
NESTED = 20  # Judgements and replays shown with a trace.
NEW = (
    "id", "ts", "feature", "model", "prompt_version", "session_id", "system", "input", "output", "error",
    "stop_reason", "expects", "status", "input_tokens", "output_tokens", "cache_read_input_tokens",
    "cache_creation_input_tokens", "metadata", "latency_ms", "cost_usd", "cost_note", "checks", "size",
)
INSERT = (
    f"INSERT INTO llm_observability_traces (org_id, {', '.join(NEW)}) "  # noqa: S608
    f"VALUES (%(org)s, {', '.join(f'%({c})s' for c in NEW)}) ON CONFLICT (org_id, id) DO NOTHING RETURNING size"
)
INFO = """id, ts, feature, model, prompt_version, status, latency_ms, cost_usd,
    (SELECT count(*) FROM jsonb_object_keys(checks)) AS failed_checks"""
DETAILS = """input, session_id, system, output, error, stop_reason, expects, input_tokens, output_tokens,
    cache_read_input_tokens, cache_creation_input_tokens, metadata, cost_note, checks, human_good, human_note,
    human_by"""
JUDGEMENT = "id, trace_id, sample_id, status, criterion, passed, quote, reason, problem, created_by, created_at"
REPLAY = """id, trace_id, status, problem, system, model, output, latency_ms, checks, fixed, broken, diff,
    created_by, created_at"""
ALERT = "id, feature, metric, message, status, first_seen, last_seen, acknowledged_by"
STATS = """count(*) AS calls, count(*) FILTER (WHERE status = 'error') AS errors,
    count(*) FILTER (WHERE failed) AS failed_checks, coalesce(sum(cost_usd), 0) AS cost_usd,
    count(*) FILTER (WHERE cost_usd IS NULL) AS unpriced,
    percentile_disc(ARRAY[0.5, 0.95, 0.99]) WITHIN GROUP (ORDER BY latency_ms) FILTER (WHERE status = 'ok') AS latency,
    coalesce(sum(prompt_tokens + output_tokens), 0)::bigint AS tokens"""


class PostgresObservability(OrganizationStore):
    async def _row_count(self, sql: str, **values: object) -> int:
        return (await self._db.execute(sql, {"org": self._org, **values})).rowcount

    async def _add(self, sql: str, **values: object) -> UUID:
        row = await self._one(sql, **values)
        assert row is not None  # noqa: S101
        return row["id"]

    # The project

    async def _lock_project(self) -> None:
        await self._one("SELECT 1 FROM llm_observability_projects WHERE org_id = %(org)s FOR UPDATE")

    async def open_project(self) -> bool:
        created = await self._row_count(
            "INSERT INTO llm_observability_projects (org_id) VALUES (%(org)s) ON CONFLICT DO NOTHING"
        )
        await self._lock_project()
        return created > 0

    async def stored_bytes(self) -> int:
        row = await self._one("SELECT bytes FROM llm_observability_projects WHERE org_id = %(org)s")
        return row["bytes"] if row else 0

    async def _count(self, traces: int, size: int) -> None:
        await self._row_count(
            """UPDATE llm_observability_projects SET traces = traces + %(traces)s, bytes = bytes + %(size)s
               WHERE org_id = %(org)s""",
            traces=traces, size=size,
        )

    async def _delete(self, condition: str, **values: object) -> int:
        await self._lock_project()
        rows = await self._all(
            f"DELETE FROM llm_observability_traces WHERE org_id = %(org)s AND {condition} RETURNING size",  # noqa: S608
            **values,
        )
        await self._count(-len(rows), -sum(r["size"] for r in rows))
        return len(rows)

    # Traces

    async def add_traces(self, rows: Sequence[Mapping[str, Any]]) -> int:
        sizes = []
        async with self._db.cursor() as cursor:
            values = [
                {**r, "org": self._org, "metadata": Jsonb(r["metadata"]), "checks": Jsonb(r["checks"])} for r in rows
            ]
            await cursor.executemany(INSERT, values, returning=True)
            async for result in cursor.results():
                if row := await result.fetchone():
                    sizes.append(row["size"])
        await self._count(len(sizes), sum(sizes))
        return len(sizes)

    async def trace(self, trace_id: str) -> Trace | None:
        row = await self._one(
            f"SELECT {INFO}, {DETAILS} FROM llm_observability_traces WHERE org_id = %(org)s AND id = %(id)s",  # noqa: S608
            id=trace_id,
        )
        if row is None:
            return None
        nested = "WHERE org_id = %(org)s AND trace_id = %(id)s ORDER BY id DESC LIMIT %(limit)s"
        judgements = await self._all(
            f"SELECT {JUDGEMENT} FROM llm_observability_judgements {nested}", id=trace_id, limit=NESTED  # noqa: S608
        )
        replays = await self._all(
            f"SELECT {REPLAY} FROM llm_observability_replays {nested}", id=trace_id, limit=NESTED  # noqa: S608
        )
        return Trace(**row, judgements=[_judgement(j) for j in judgements], replays=[_replay(r) for r in replays])

    async def search(self, search: Search, limit: int) -> list[TraceInfo]:
        filters = ["org_id = %(org)s"]
        if search.feature:
            filters.append("feature = %(feature)s")
        if search.problem:
            filters.append("(failed OR status = 'error')")  # This part of the filter has an index.
            if search.problem == "error":
                filters.append("status = 'error'")
            elif search.problem != "any":
                filters.append("checks ? %(problem)s")
        if search.before:
            filters.append(
                "(ts, id) < (SELECT ts, id FROM llm_observability_traces WHERE org_id = %(org)s AND id = %(before)s)"
            )
        matches = "strpos(lower(input), lower(%(text)s)) > 0 OR strpos(lower(output), lower(%(text)s)) > 0"
        rows = await self._all(
            f"""SELECT {INFO}, left(input, 160) AS input FROM (
                  SELECT * FROM llm_observability_traces WHERE {' AND '.join(filters)}
                  ORDER BY ts DESC, id DESC LIMIT %(searched)s) found
                WHERE {matches if search.text else 'true'} ORDER BY ts DESC, id DESC LIMIT %(limit)s""",  # noqa: S608
            feature=search.feature, problem=search.problem, before=search.before, text=search.text, limit=limit,
            searched=SEARCHED if search.text else limit,
        )
        return [TraceInfo(**r) for r in rows]

    async def features(self, limit: int) -> list[str]:
        """Jumps from one name to the next in the index, because each name has many traces."""
        rows = await self._all(
            """WITH RECURSIVE names AS (
                 (SELECT feature FROM llm_observability_traces WHERE org_id = %(org)s ORDER BY feature LIMIT 1)
                 UNION ALL
                 SELECT (SELECT feature FROM llm_observability_traces WHERE org_id = %(org)s AND feature > n.feature
                         ORDER BY feature LIMIT 1) FROM names n WHERE n.feature IS NOT NULL)
               SELECT feature FROM names WHERE feature IS NOT NULL LIMIT %(limit)s""",
            limit=limit,
        )
        return [r["feature"] for r in rows]

    async def set_feedback(self, trace_id: str, good: bool, note: str | None, actor: str) -> bool:
        return await self._row_count(
            """UPDATE llm_observability_traces SET human_good = %(good)s,
               human_note = coalesce(%(note)s, human_note), human_by = %(actor)s
               WHERE org_id = %(org)s AND id = %(id)s""",
            id=trace_id, good=good, note=note, actor=actor,
        ) > 0

    async def grow_trace(self, trace_id: str, size: int) -> None:
        if await self._row_count(
            "UPDATE llm_observability_traces SET size = size + %(size)s WHERE org_id = %(org)s AND id = %(id)s",
            id=trace_id, size=size,
        ):
            await self._count(0, size)

    async def delete_trace(self, trace_id: str) -> bool:
        return await self._delete("id = %(id)s", id=trace_id) > 0

    async def delete_older(self, than: datetime, limit: int) -> int:
        return await self._delete(
            """id IN (SELECT id FROM llm_observability_traces WHERE org_id = %(org)s AND ts < %(than)s
                      ORDER BY ts LIMIT %(limit)s)""",
            than=than, limit=limit,
        )

    async def delete_demo(self) -> int:
        return await self._delete(
            "starts_with(id, %(prefix)s) AND metadata @> '{\"synthetic\": true}'", prefix=DEMO_PREFIX
        )

    # Numbers

    async def totals(self, period: Period, feature: str | None) -> Totals:
        rows = await self._all(
            f"""SELECT grouping(step) = 0 AS is_step, grouping(feature) = 0 AS is_feature,
                       grouping(model) = 0 AS is_model, step, feature, model, {STATS}
                FROM (SELECT *, floor(extract(epoch FROM ts - %(first)s) / %(seconds)s)::int AS step
                      FROM llm_observability_traces WHERE org_id = %(org)s AND ts >= %(start)s AND ts < %(end)s
                        {_of(feature)}) calls
                GROUP BY GROUPING SETS ((), (step), (feature), (model)) ORDER BY calls DESC""",  # noqa: S608
            start=period.start, end=period.end, first=period.steps[0], seconds=period.step_hours * 3600,
            feature=feature,
        )
        return Totals(
            total=next(_stats(r) for r in rows if not (r["is_step"] or r["is_feature"] or r["is_model"])),
            by_step={r["step"]: _stats(r) for r in rows if r["is_step"]},
            by_feature=[(r["feature"], _stats(r)) for r in rows if r["is_feature"]][:GROUPS],
            by_model=[(r["model"], _stats(r)) for r in rows if r["is_model"]][:GROUPS],
        )

    async def previous(self, period: Period, feature: str | None) -> Stats:
        row = await self._one(
            f"""SELECT {STATS} FROM llm_observability_traces
                WHERE org_id = %(org)s AND ts >= %(start)s AND ts < %(end)s {_of(feature)}""",  # noqa: S608
            start=period.start - timedelta(hours=period.hours), end=period.start, feature=feature,
        )
        return _stats(row) if row else Stats()

    async def call_counts(
        self, start: datetime, cut: datetime, end: datetime, limit: int
    ) -> dict[str, tuple[int, int]]:
        rows = await self._all(
            """SELECT feature, count(*) FILTER (WHERE ts < %(cut)s) AS before,
                      count(*) FILTER (WHERE ts >= %(cut)s) AS after
               FROM llm_observability_traces WHERE org_id = %(org)s AND ts >= %(start)s AND ts < %(end)s
               GROUP BY feature ORDER BY count(*) DESC LIMIT %(limit)s""",
            start=start, cut=cut, end=end, limit=limit,
        )
        return {r["feature"]: (r["before"], r["after"]) for r in rows}

    async def window(self, feature: str, start: datetime, end: datetime, calls: int, sample: int) -> Window:
        """The order by hash is random but the same each time, so a repeated scan gives the same answer."""
        order = "ORDER BY hashtextextended(id, 0) LIMIT %(sample)s" if calls > sample else ""
        rows = await self._all(
            f"""SELECT model, status, failed, latency_ms, prompt_tokens, output_tokens FROM llm_observability_traces
                WHERE org_id = %(org)s AND feature = %(feature)s AND ts >= %(start)s AND ts < %(end)s {order}""",  # noqa: S608
            feature=feature, start=start, end=end, sample=sample,
        )
        return Window(calls, rows)

    # Judgements and replays

    async def add_judgement(self, trace_id: str, criterion: str, actor: str, sample_id: UUID | None = None) -> UUID:
        return await self._add(
            """INSERT INTO llm_observability_judgements (org_id, trace_id, sample_id, criterion, created_by)
               VALUES (%(org)s, %(trace)s, %(sample)s, %(criterion)s, %(actor)s) RETURNING id""",
            trace=trace_id, sample=sample_id, criterion=criterion, actor=actor,
        )

    async def judgement(self, judgement_id: UUID) -> Judgement | None:
        row = await self._one(
            f"SELECT {JUDGEMENT} FROM llm_observability_judgements WHERE org_id = %(org)s AND id = %(id)s",  # noqa: S608
            id=judgement_id,
        )
        return _judgement(row) if row else None

    async def sample(self, sample_id: UUID) -> list[Judgement]:
        rows = await self._all(
            f"""SELECT {JUDGEMENT} FROM llm_observability_judgements
                WHERE org_id = %(org)s AND sample_id = %(sample)s ORDER BY id""",  # noqa: S608
            sample=sample_id,
        )
        return [_judgement(r) for r in rows]

    async def pick(self, period: Period, feature: str | None, max_size: int, n: int) -> tuple[int, list[str]]:
        rows = await self._all(
            f"""SELECT id, count(*) OVER () AS available FROM llm_observability_traces
                WHERE org_id = %(org)s AND ts >= %(start)s AND ts < %(end)s AND status = 'ok' AND size <= %(size)s
                  {_of(feature)} ORDER BY random() LIMIT %(n)s""",  # noqa: S608
            start=period.start, end=period.end, size=max_size, feature=feature, n=n,
        )
        return (rows[0]["available"], [r["id"] for r in rows]) if rows else (0, [])

    async def finish_judgement(self, judgement_id: UUID, verdict: CheckedVerdict) -> bool:
        return await self._row_count(
            """UPDATE llm_observability_judgements SET status = 'done', passed = %(passed)s, quote = %(quote)s,
               reason = %(reason)s, problem = %(problem)s
               WHERE org_id = %(org)s AND id = %(id)s AND status = 'working'""",
            id=judgement_id, **asdict(verdict),
        ) > 0

    async def fail_judgement(self, judgement_id: UUID, problem: str) -> bool:
        return await self._row_count(
            """UPDATE llm_observability_judgements SET status = 'failed', problem = %(problem)s
               WHERE org_id = %(org)s AND id = %(id)s AND status = 'working'""",
            id=judgement_id, problem=problem,
        ) > 0

    async def judged_pairs(self) -> dict[tuple[bool, bool], int]:
        rows = await self._all(
            """SELECT t.human_good AS human, j.passed AS judge, count(*) AS n FROM llm_observability_traces t
               CROSS JOIN LATERAL (SELECT passed FROM llm_observability_judgements
                 WHERE org_id = %(org)s AND trace_id = t.id AND passed IS NOT NULL ORDER BY id DESC LIMIT 1) j
               WHERE t.org_id = %(org)s AND t.human_good IS NOT NULL GROUP BY 1, 2"""
        )
        return {(r["human"], r["judge"]): r["n"] for r in rows}

    async def add_replay(self, trace_id: str, system: str, model: str, actor: str) -> UUID:
        return await self._add(
            """INSERT INTO llm_observability_replays (org_id, trace_id, system, model, created_by)
               VALUES (%(org)s, %(trace)s, %(system)s, %(model)s, %(actor)s) RETURNING id""",
            trace=trace_id, system=system, model=model, actor=actor,
        )

    async def replay(self, replay_id: UUID) -> Replay | None:
        row = await self._one(
            f"SELECT {REPLAY} FROM llm_observability_replays WHERE org_id = %(org)s AND id = %(id)s",  # noqa: S608
            id=replay_id,
        )
        return _replay(row) if row else None

    async def finish_replay(self, replay_id: UUID, result: Comparison, latency_ms: float) -> bool:
        return await self._row_count(
            """UPDATE llm_observability_replays SET status = 'done', output = %(output)s, latency_ms = %(latency)s,
               checks = %(checks)s, fixed = %(fixed)s, broken = %(broken)s, diff = %(diff)s
               WHERE org_id = %(org)s AND id = %(id)s AND status = 'working'""",
            id=replay_id, output=result.output, latency=latency_ms, checks=Jsonb(result.checks), fixed=result.fixed,
            broken=result.broken, diff=Jsonb(result.diff),
        ) > 0

    async def fail_replay(self, replay_id: UUID, problem: str) -> bool:
        return await self._row_count(
            """UPDATE llm_observability_replays SET status = 'failed', problem = %(problem)s
               WHERE org_id = %(org)s AND id = %(id)s AND status = 'working'""",
            id=replay_id, problem=problem,
        ) > 0

    # Scans and alerts

    async def scan(self) -> Scan:
        row = await self._one(
            """SELECT scan_status AS status, scan_run AS run, scan_error AS error, scanned_at AS finished_at,
                      scan_report AS features FROM llm_observability_projects WHERE org_id = %(org)s"""
        )
        if row is None:
            return Scan(None, 0, None, None, [])
        values: Row = row | {"status": Work(row["status"]) if row["status"] else None}
        return Scan(**values)

    async def start_scan(self) -> int | None:
        row = await self._one(
            """UPDATE llm_observability_projects SET scan_status = 'working', scan_run = scan_run + 1, scan_error = NULL
               WHERE org_id = %(org)s AND scan_status IS DISTINCT FROM 'working' RETURNING scan_run"""
        )
        return row["scan_run"] if row else None

    async def finish_scan(self, run: int, report: Sequence[FeatureDrift]) -> bool:
        return await self._row_count(
            """UPDATE llm_observability_projects SET scan_status = 'done', scanned_at = now(), scan_report = %(report)s
               WHERE org_id = %(org)s AND scan_run = %(run)s AND scan_status = 'working'""",
            run=run, report=Jsonb([asdict(r) for r in report]),
        ) > 0

    async def fail_scan(self, run: int, error: str) -> bool:
        return await self._row_count(
            """UPDATE llm_observability_projects SET scan_status = 'failed', scan_error = %(error)s
               WHERE org_id = %(org)s AND scan_run = %(run)s AND scan_status = 'working'""",
            run=run, error=error,
        ) > 0

    async def sync_alerts(self, findings: Sequence[Finding], undecided: Sequence[str] = ()) -> None:
        async with self._db.cursor() as cursor:
            await cursor.executemany(
                """INSERT INTO llm_observability_alerts (org_id, feature, metric, message) VALUES (%s, %s, %s, %s)
                   ON CONFLICT (org_id, feature, metric) WHERE status <> 'resolved'
                   DO UPDATE SET message = EXCLUDED.message, last_seen = now()""",
                [(self._org, f.feature, f.metric, f.message) for f in findings],
            )
        await self._row_count(
            """UPDATE llm_observability_alerts SET status = 'resolved'
               WHERE org_id = %(org)s AND status <> 'resolved' AND feature <> ALL(%(undecided)s) AND NOT EXISTS (
                 SELECT 1 FROM unnest(%(features)s::text[], %(metrics)s::text[]) f(feature, metric)
                 WHERE f.feature = llm_observability_alerts.feature AND f.metric = llm_observability_alerts.metric)""",
            features=[f.feature for f in findings], metrics=[f.metric for f in findings],
            undecided=list(undecided),
        )

    async def alerts(self, active: bool | None, before: UUID | None, limit: int) -> list[Alert]:
        filters = "" if active is None else f" AND status {'<>' if active else '='} 'resolved'"
        older = " AND id < %(before)s" if before else ""
        rows = await self._all(
            f"""SELECT {ALERT} FROM llm_observability_alerts WHERE org_id = %(org)s{filters}{older}
                ORDER BY id DESC LIMIT %(limit)s""",  # noqa: S608
            before=before, limit=limit,
        )
        return [Alert(**r) for r in rows]

    async def alert(self, alert_id: UUID) -> Alert | None:
        row = await self._one(
            f"SELECT {ALERT} FROM llm_observability_alerts WHERE org_id = %(org)s AND id = %(id)s", id=alert_id  # noqa: S608
        )
        return Alert(**row) if row else None

    async def acknowledge(self, alert_id: UUID, actor: str) -> bool:
        return await self._row_count(
            """UPDATE llm_observability_alerts SET status = 'acknowledged', acknowledged_by = %(actor)s
               WHERE org_id = %(org)s AND id = %(id)s AND status = 'open'""",
            id=alert_id, actor=actor,
        ) > 0

    # Upkeep

    async def next_upkeep(self, run: int) -> bool:
        return await self._row_count(
            """UPDATE llm_observability_projects SET upkeep_run = upkeep_run + 1
               WHERE org_id = %(org)s AND upkeep_run = %(run)s""",
            run=run,
        ) > 0

    async def close_empty_project(self) -> bool:
        await self._lock_project()
        await self._row_count("DELETE FROM llm_observability_projects WHERE org_id = %(org)s AND traces = 0")
        if await self._one("SELECT 1 FROM llm_observability_projects WHERE org_id = %(org)s"):
            return False
        await self.sync_alerts([])
        return True


def _of(feature: str | None) -> str:
    return "AND feature = %(feature)s" if feature else ""


def _stats(row: Row) -> Stats:
    p50, p95, p99 = row["latency"] or (None, None, None)
    names = ("calls", "errors", "failed_checks", "cost_usd", "unpriced", "tokens")
    return Stats(p50_ms=p50, p95_ms=p95, p99_ms=p99, **{n: row[n] for n in names})


def _judgement(row: Row) -> Judgement:
    values: Row = row | {"status": Work(row["status"])}
    return Judgement(**values)


def _replay(row: Row) -> Replay:
    values: Row = row | {"status": Work(row["status"])}
    return Replay(**values)


@dataclass(frozen=True)
class ObservabilitySession:
    store: PostgresObservability
    jobs: PostgresJobs


class PostgresObservabilityUnits:
    def __init__(self, database: Database):
        self._database = database

    @asynccontextmanager
    async def __call__(self, org_id: UUID) -> AsyncIterator[ObservabilitySession]:
        async with self._database.transaction(org_id) as connection:
            yield ObservabilitySession(PostgresObservability(connection, org_id), PostgresJobs(connection))
