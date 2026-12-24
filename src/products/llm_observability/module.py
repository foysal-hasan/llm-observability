"""Connects the parts of LLM observability and hands them to the service."""

from __future__ import annotations

import json
from collections.abc import Awaitable, Callable
from decimal import Decimal
from pathlib import Path
from uuid import UUID

from foundation.infrastructure.jobs import Job
from foundation.services import JobHandler, ProductModule, Services

from .api.routes import build_router
from .application.evaluation import JUDGE_JOB, PRODUCT, REPLAY_JOB, Evaluation
from .application.scanning import SCAN_JOB, Scanning
from .application.storage import UPKEEP_JOB
from .application.traces import DEMO_JOB, Traces
from .application.upkeep import Upkeep
from .domain.drift import DriftRules
from .domain.pricing import PriceTable
from .infrastructure.store import PostgresObservabilityUnits

DATA = Path(__file__).parent / "data"


def _read(name: str) -> str:
    return (DATA / name).read_text(encoding="utf-8")


def load_prices() -> PriceTable:
    return PriceTable(json.loads(_read("prices.json"), parse_float=Decimal)["models"])


def load_drift_rules() -> DriftRules:
    return DriftRules(**json.loads(_read("drift_rules.json"))["rules"])


def create(services: Services) -> ProductModule:
    units = PostgresObservabilityUnits(services.database)
    traces = Traces(units, load_prices())
    evaluation = Evaluation(units, services.model, services.settings.claude_model)
    scanning, upkeep = Scanning(units, load_drift_rules()), Upkeep(units)

    async def load_demo(job: Job) -> None:
        await traces.load_demo(_org(job))

    return ProductModule(
        slug=PRODUCT,
        name="LLM observability",
        summary="See the cost, speed and quality of your own AI features, and get alerts when they change.",
        router=build_router(traces, evaluation, scanning),
        jobs={
            DEMO_JOB: load_demo,
            JUDGE_JOB: _by_id(evaluation.run_judge),
            REPLAY_JOB: _by_id(evaluation.run_replay),
            SCAN_JOB: _by_run(scanning.run),
            UPKEEP_JOB: _by_run(upkeep.run),
        },
        failed_jobs={
            JUDGE_JOB: _by_id(evaluation.give_up_judge),
            REPLAY_JOB: _by_id(evaluation.give_up_replay),
            SCAN_JOB: _by_run(scanning.give_up),
            UPKEEP_JOB: _by_run(upkeep.queue_next),
        },
    )


def _org(job: Job) -> UUID:
    if job.org_id is None:
        raise ValueError(f"{job.kind} needs an organization")
    return job.org_id


def _by_id(work: Callable[[UUID, UUID], Awaitable[None]]) -> JobHandler:
    async def handle(job: Job) -> None:
        await work(_org(job), UUID(job.payload["id"]))

    return handle


def _by_run(work: Callable[[UUID, int], Awaitable[None]]) -> JobHandler:
    async def handle(job: Job) -> None:
        await work(_org(job), job.payload["run"])

    return handle
