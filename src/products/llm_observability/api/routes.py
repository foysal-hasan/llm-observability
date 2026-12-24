"""HTTP routes. They translate between JSON and the use cases, and nothing else."""

from __future__ import annotations

from typing import Annotated, Literal
from uuid import UUID

from fastapi import APIRouter, Path, Query

from foundation.api.dependencies import PrincipalDep
from products.llm_observability.application.evaluation import Evaluation
from products.llm_observability.application.ports import Search
from products.llm_observability.application.scanning import Scanning
from products.llm_observability.application.traces import Traces
from products.llm_observability.domain.checks import CheckName
from products.llm_observability.domain.traces import Text

from .schemas import (
    AgreementOut,
    AlertOut,
    Batch,
    FeedbackIn,
    IngestedOut,
    JudgeIn,
    JudgementOut,
    OverviewOut,
    ReplayIn,
    ReplayOut,
    SampleIn,
    SampleOut,
    SampleStartOut,
    ScanOut,
    TraceInfoOut,
    TraceOut,
)

Limit = Annotated[int, Query(ge=1, le=100)]
Hours = Annotated[int, Query(ge=1, le=2_160)]
Feature = Annotated[Text | None, Query(max_length=100)]
TraceId = Annotated[str, Path(max_length=100, pattern=r"^\w[\w.:-]*$")]
BeforeTrace = Annotated[Text | None, Query(max_length=100, description="Return traces older than this id")]
Problem = Literal["any", "error"] | CheckName


def build_router(traces: Traces, evaluation: Evaluation, scanning: Scanning) -> APIRouter:
    router = APIRouter(tags=["LLM observability"])

    @router.post("/traces", status_code=202)
    async def ingest(body: Batch, who: PrincipalDep) -> IngestedOut:
        """Send up to 1000 calls, 5 MB together. Known ids are ignored, so sending again is safe. Emails, keys
        and card numbers are masked before anything is stored."""
        return IngestedOut.model_validate(await traces.ingest(who.org_id, body.traces))

    @router.get("/traces")
    async def search(
        who: PrincipalDep, feature: Feature = None, problem: Problem | None = None,
        q: Annotated[Text | None, Query(max_length=200, description="Reads the newest 5000 matching traces")] = None,
        before: BeforeTrace = None, limit: Limit = 50,
    ) -> list[TraceInfoOut]:
        """Newest first. `q` looks for text in inputs and outputs, `problem` for errors or one failed check."""
        found = await traces.search(who.org_id, Search(feature, problem, q, before), limit)
        return [TraceInfoOut.model_validate(t) for t in found]

    @router.get("/traces/{trace_id}")
    async def get_trace(trace_id: TraceId, who: PrincipalDep) -> TraceOut:
        """One call with its texts, cost, failed checks, feedback, judgements and replays."""
        return TraceOut.model_validate(await traces.get(who.org_id, trace_id))

    @router.delete("/traces/{trace_id}", status_code=204)
    async def delete_trace(trace_id: TraceId, who: PrincipalDep) -> None:
        """Deletes the trace with its judgements and replays."""
        await traces.delete(who.org_id, trace_id)

    @router.put("/traces/{trace_id}/feedback")
    async def give_feedback(trace_id: TraceId, body: FeedbackIn, who: PrincipalDep) -> TraceOut:
        """Says whether the output was good. It replaces earlier feedback on this trace."""
        return TraceOut.model_validate(
            await traces.give_feedback(who.org_id, trace_id, body.good, body.note, who.actor)
        )

    @router.post("/traces/{trace_id}/judgements", status_code=202)
    async def judge(trace_id: TraceId, body: JudgeIn, who: PrincipalDep) -> JudgementOut:
        """The AI judges in the background. Read the trace until the judgement is no longer `working`."""
        return JudgementOut.model_validate(await evaluation.judge(who.org_id, trace_id, body.criterion, who.actor))

    @router.post("/traces/{trace_id}/replays", status_code=202)
    async def replay(trace_id: TraceId, body: ReplayIn, who: PrincipalDep) -> ReplayOut:
        """Runs the logged input again in the background, on this service's model and your AI allowance."""
        return ReplayOut.model_validate(await evaluation.replay(who.org_id, trace_id, body.system, who.actor))

    @router.post("/samples", status_code=202)
    async def judge_sample(body: SampleIn, who: PrincipalDep) -> SampleStartOut:
        """Judges a random sample of recent successful calls in the background."""
        return SampleStartOut.model_validate(
            await evaluation.judge_sample(who.org_id, body.hours, body.feature, body.criterion, body.n, who.actor)
        )

    @router.get("/samples/{sample_id}")
    async def get_sample(sample_id: UUID, who: PrincipalDep) -> SampleOut:
        """The verdicts of a sample so far, and the share that passed."""
        return SampleOut.model_validate(await evaluation.sample(who.org_id, sample_id))

    @router.get("/agreement")
    async def agreement(who: PrincipalDep) -> AgreementOut:
        """How often the AI judge agrees with your team's feedback."""
        return AgreementOut.model_validate(await evaluation.agreement(who.org_id))

    @router.get("/overview")
    async def overview(who: PrincipalDep, hours: Hours = 24, feature: Feature = None) -> OverviewOut:
        """Calls, errors, failed checks, latency and cost: in total, over time, by feature and by model."""
        return OverviewOut.of(await traces.overview(who.org_id, hours, feature))

    @router.get("/features")
    async def features(who: PrincipalDep) -> list[str]:
        """The names of up to 200 features that have traces."""
        return await traces.features(who.org_id)

    @router.post("/scan", status_code=202)
    async def start_scan(who: PrincipalDep) -> ScanOut:
        """Compares the last 24 hours with the 7 days before. This also happens every hour by itself."""
        return ScanOut.model_validate(await scanning.start(who.org_id))

    @router.get("/scan")
    async def last_scan(who: PrincipalDep) -> ScanOut:
        """The last scan, with what it found for each feature."""
        return ScanOut.model_validate(await scanning.last(who.org_id))

    @router.get("/alerts")
    async def alerts(
        who: PrincipalDep, active: bool | None = None,
        before: Annotated[UUID | None, Query(description="Return alerts older than this id")] = None,
        limit: Limit = 50,
    ) -> list[AlertOut]:
        """Newest first. `active=true` leaves out resolved alerts."""
        return [AlertOut.model_validate(a) for a in await scanning.alerts(who.org_id, active, before, limit)]

    @router.post("/alerts/{alert_id}/acknowledge")
    async def acknowledge(alert_id: UUID, who: PrincipalDep) -> AlertOut:
        """Marks an open alert as seen, with your name. It still closes by itself."""
        return AlertOut.model_validate(await scanning.acknowledge(who.org_id, alert_id, who.actor))

    @router.post("/demo", status_code=202)
    async def load_demo(who: PrincipalDep) -> None:
        """Adds about 2500 invented traces with a planted incident. Their ids start with `demo-`."""
        await traces.request_demo(who.org_id)

    @router.delete("/demo", status_code=204)
    async def delete_demo(who: PrincipalDep) -> None:
        """Deletes the invented traces and nothing else."""
        await traces.delete_demo(who.org_id)

    return router
