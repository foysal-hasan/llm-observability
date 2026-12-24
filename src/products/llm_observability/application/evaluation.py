"""Judging and replaying logged calls with the AI, always in the background and on the customer's allowance."""

from __future__ import annotations

import asyncio
import time
from dataclasses import dataclass
from datetime import UTC, datetime
from uuid import UUID, uuid4

from foundation.application.ports import LanguageModel
from foundation.domain.errors import InvalidInput, LimitReached, NotFound, Unavailable
from products.llm_observability.domain.evaluation import (
    JUDGE_INSTRUCTIONS,
    MAX_AI_CHARACTERS,
    Answer,
    Verdict,
    compare_outputs,
    judge_prompt,
    verify,
)
from products.llm_observability.domain.metrics import Agreement, Period, agreement
from products.llm_observability.domain.records import Judgement, Replay, Work
from products.llm_observability.domain.redaction import redact

from .ports import Unit, Units
from .storage import find_trace, grow_trace

PRODUCT = "llm-observability"
JUDGE_JOB = "llm_observability.judge"
REPLAY_JOB = "llm_observability.replay"
JUDGEMENT_BYTES, REPLAY_BYTES = 2_000, 40_000  # Room for the answer, counted before it is known.
TOO_LONG = f"The AI reads calls of up to {MAX_AI_CHARACTERS:,} characters. This one is longer."
APP_FAILED = "The app failed while working on this."


@dataclass(frozen=True)
class SampleStart:
    id: UUID
    available: int
    judged: int


@dataclass(frozen=True)
class SampleResult:
    id: UUID
    working: int
    judged: int
    rejected: int
    failed: int
    pass_rate: float | None
    results: list[Judgement]


class Evaluation:
    def __init__(self, units: Units, model: LanguageModel, model_name: str):
        self._units, self._model, self._model_name = units, model, model_name

    async def judge(self, org_id: UUID, trace_id: str, criterion: str, actor: str) -> Judgement:
        criterion = redact(criterion)
        async with self._units(org_id) as unit:
            trace = await find_trace(unit, trace_id)
            if trace.status != "ok":
                raise InvalidInput("A failed call has no output to judge.")
            if trace.characters > MAX_AI_CHARACTERS:
                raise InvalidInput(TOO_LONG)
            await grow_trace(unit, org_id, trace_id, JUDGEMENT_BYTES + len(criterion.encode()))
            judgement_id = await unit.store.add_judgement(trace_id, criterion, actor)
            await unit.jobs.add(JUDGE_JOB, {"id": str(judgement_id)}, org_id)
            return await _judgement(unit, judgement_id)

    async def judge_sample(
        self, org_id: UUID, hours: int, feature: str | None, criterion: str, n: int, actor: str
    ) -> SampleStart:
        criterion, sample_id = redact(criterion), uuid4()
        async with self._units(org_id) as unit:
            period = Period(datetime.now(UTC), hours)
            available, picked = await unit.store.pick(period, feature, MAX_AI_CHARACTERS, n)
            if not picked:
                raise InvalidInput("There are no successful calls to judge in this period.")
            for trace_id in picked:
                await grow_trace(unit, org_id, trace_id, JUDGEMENT_BYTES + len(criterion.encode()))
                judgement_id = await unit.store.add_judgement(trace_id, criterion, actor, sample_id)
                await unit.jobs.add(JUDGE_JOB, {"id": str(judgement_id)}, org_id)
        return SampleStart(sample_id, available, len(picked))

    async def sample(self, org_id: UUID, sample_id: UUID) -> SampleResult:
        async with self._units(org_id) as unit:
            results = await unit.store.sample(sample_id)
        if not results:
            raise NotFound("There is no such sample.")
        done = [r for r in results if r.status is Work.DONE]
        valid = [r for r in done if r.passed is not None]
        return SampleResult(
            sample_id, sum(r.status is Work.WORKING for r in results), len(done), len(done) - len(valid),
            sum(r.status is Work.FAILED for r in results),
            sum(bool(r.passed) for r in valid) / len(valid) if valid else None, results,
        )

    async def run_judge(self, org_id: UUID, judgement_id: UUID) -> None:
        async with self._units(org_id) as unit:
            judgement, plan = await unit.store.judgement(judgement_id), await unit.store.plan()
            trace = await unit.store.trace(judgement.trace_id) if judgement else None
        if judgement is None or trace is None or judgement.status is not Work.WORKING:
            return
        try:
            verdict = await self._model.structured(
                org_id=org_id, plan=plan, product=PRODUCT, system=JUDGE_INSTRUCTIONS,
                prompt=judge_prompt(judgement.criterion, trace.system, trace.input, trace.output), schema=Verdict,
            )
        except (LimitReached, Unavailable) as e:
            await self._fail_judge(org_id, judgement_id, e.message)
            return
        async with self._units(org_id) as unit:
            await unit.store.finish_judgement(judgement_id, verify(verdict, trace.output))

    async def give_up_judge(self, org_id: UUID, judgement_id: UUID) -> None:
        await self._fail_judge(org_id, judgement_id, APP_FAILED)

    async def _fail_judge(self, org_id: UUID, judgement_id: UUID, problem: str) -> None:
        async with self._units(org_id) as unit:
            await unit.store.fail_judgement(judgement_id, problem)

    async def agreement(self, org_id: UUID) -> Agreement:
        async with self._units(org_id) as unit:
            return agreement(await unit.store.judged_pairs())

    async def replay(self, org_id: UUID, trace_id: str, system: str | None, actor: str) -> Replay:
        async with self._units(org_id) as unit:
            trace = await find_trace(unit, trace_id)
            prompt = trace.system if system is None else redact(system)
            if not prompt.strip() or not trace.input.strip():
                raise InvalidInput("A replay needs a system prompt and an input.")
            if len(prompt) + len(trace.input) > MAX_AI_CHARACTERS:
                raise InvalidInput(TOO_LONG)
            await grow_trace(unit, org_id, trace_id, REPLAY_BYTES + len(prompt.encode()))
            replay_id = await unit.store.add_replay(trace_id, prompt, self._model_name, actor)
            await unit.jobs.add(REPLAY_JOB, {"id": str(replay_id)}, org_id)
            return await _replay(unit, replay_id)

    async def run_replay(self, org_id: UUID, replay_id: UUID) -> None:
        async with self._units(org_id) as unit:
            replay, plan = await unit.store.replay(replay_id), await unit.store.plan()
            trace = await unit.store.trace(replay.trace_id) if replay else None
        if replay is None or trace is None or replay.status is not Work.WORKING:
            return
        started = time.perf_counter()
        try:
            answer = await self._model.structured(
                org_id=org_id, plan=plan, product=PRODUCT, system=replay.system, prompt=trace.input, schema=Answer
            )
        except (LimitReached, Unavailable) as e:
            await self._fail_replay(org_id, replay_id, e.message)
            return
        latency_ms = (time.perf_counter() - started) * 1000
        result = await asyncio.to_thread(
            compare_outputs, replay.system, trace.expects, trace.output, dict(trace.checks), answer.output
        )
        async with self._units(org_id) as unit:
            await unit.store.finish_replay(replay_id, result, latency_ms)

    async def give_up_replay(self, org_id: UUID, replay_id: UUID) -> None:
        await self._fail_replay(org_id, replay_id, APP_FAILED)

    async def _fail_replay(self, org_id: UUID, replay_id: UUID, problem: str) -> None:
        async with self._units(org_id) as unit:
            await unit.store.fail_replay(replay_id, problem)


async def _judgement(unit: Unit, judgement_id: UUID) -> Judgement:
    judgement = await unit.store.judgement(judgement_id)
    if judgement is None:
        raise NotFound("There is no such judgement.")
    return judgement


async def _replay(unit: Unit, replay_id: UUID) -> Replay:
    replay = await unit.store.replay(replay_id)
    if replay is None:
        raise NotFound("There is no such replay.")
    return replay
