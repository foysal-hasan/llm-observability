import asyncio
from datetime import UTC, datetime, timedelta
from typing import Any

import httpx
import pytest

from foundation.domain.errors import Unavailable
from foundation.infrastructure.jobs import MAX_ATTEMPTS
from products.llm_observability.application.scanning import Scanning
from products.llm_observability.application.storage import UPKEEP_JOB
from products.llm_observability.infrastructure.store import PostgresObservabilityUnits
from products.llm_observability.module import load_drift_rules
from tests.conftest import World

pytestmark = [pytest.mark.anyio, pytest.mark.integration]
BASE = "/api/v1/llm-observability"
CALL = {
    "id": "a1", "feature": "chat", "model": "claude-opus-5-6", "system": "Be brief.", "input": "Hi", "output": "Hello",
    "latency_ms": 5, "input_tokens": 100, "output_tokens": 10,
}
PASS = {"passed": True, "quote": "Hello", "reason": "ok"}


async def send(client: httpx.AsyncClient, *changes: dict[str, Any]) -> dict[str, Any]:
    response = await client.post(f"{BASE}/traces", json={"traces": [CALL | c for c in changes]})
    assert response.status_code == 202, response.text
    return response.json()


def ago(**time: float) -> str:
    return (datetime.now(UTC) - timedelta(**time)).isoformat()


async def make_due(world: World) -> None:
    async with world.services.database.transaction() as db:
        await db.execute("UPDATE jobs SET run_at = now() WHERE failed_at IS NULL")


async def project(world: World) -> dict[str, Any] | None:
    async with world.services.database.transaction() as db:
        org = (await (await db.execute("SELECT id FROM organizations")).fetchone())["id"]
    async with world.services.database.transaction(org) as db:
        return await (await db.execute("SELECT * FROM llm_observability_projects")).fetchone()


async def test_a_program_sends_traces_with_an_api_key(world: World) -> None:
    owner = await world.sign_up("sam@example.com")
    key = (await owner.post("/api/v1/account/api-keys", json={"name": "app"})).json()["key"]
    program = world.new_client()
    assert (await program.post(f"{BASE}/traces", json={"traces": [CALL]})).status_code == 401
    program.headers["Authorization"] = f"Bearer {key}"
    masked = {"input": "I am bo@example.com", "output": "", "metadata": {"who": "bo@example.com", "n": 1}}
    assert await send(program, masked, masked) == {"accepted": 1, "duplicates": 1, "expired": 0}
    assert await send(program, {"output": "changed"}) == {"accepted": 0, "duplicates": 1, "expired": 0}
    trace = (await owner.get(f"{BASE}/traces/a1")).json()
    assert trace["input"] == "I am [EMAIL]" and trace["metadata"] == {"who": "[EMAIL]", "n": 1}
    assert trace["checks"].keys() == {"empty_output"} and trace["failed_checks"] == 1
    assert float(trace["cost_usd"]) == pytest.approx(0.0006)
    assert (await owner.get(f"{BASE}/features")).json() == ["chat"]
    assert (await owner.delete(f"{BASE}/traces/a1")).status_code == 204
    assert (await owner.get(f"{BASE}/traces/a1")).status_code == 404
    assert (await project(world) or {})["bytes"] == 0


async def test_parallel_batches_with_the_same_ids_count_once(world: World) -> None:
    client = await world.sign_up("sam@example.com")
    ids = [{"id": f"t{i}"} for i in range(50)]
    results = await asyncio.gather(*(send(client, *(ids if i % 2 else ids[::-1])) for i in range(6)))
    assert sum(r["accepted"] for r in results) == 50
    row = await project(world)
    assert row and row["traces"] == 50


async def test_bad_input(world: World) -> None:
    client = await world.sign_up("sam@example.com")
    for traces in ([], [CALL | {"latency_ms": -1}], [CALL | {"id": "a b"}], [CALL] * 1001):
        assert (await client.post(f"{BASE}/traces", json={"traces": traces})).status_code == 422
    for path in ("traces?problem=nonsense", "traces?limit=101", "overview?hours=0", "traces/a%20b"):
        assert (await client.get(f"{BASE}/{path}")).status_code == 422
    assert await send(client, {"input": "a\x00b"}) == {"accepted": 1, "duplicates": 0, "expired": 0}


async def test_search_filters_and_pages(world: World) -> None:
    client = await world.sign_up("sam@example.com")
    same = ago(minutes=5)  # Equal times must not be lost between pages.
    await send(
        client, {"id": "a", "ts": same, "input": "100% sure"}, {"id": "b", "ts": same, "input": "100 sure"},
        {"id": "c", "ts": same, "status": "error", "error": "down"}, {"id": "d", "ts": same, "output": ""},
        {"id": "e", "ts": ago(minutes=1), "feature": "tags"},
    )

    async def ids(query: str) -> list[str]:
        response = await client.get(f"{BASE}/traces?{query}")
        assert response.status_code == 200, response.text
        return [t["id"] for t in response.json()]

    assert await ids("") == ["e", "d", "c", "b", "a"]
    assert await ids("limit=2") == ["e", "d"] and await ids("limit=2&before=d") == ["c", "b"]
    assert await ids("q=100%25") == ["a"] and await ids("q=SURE") == ["b", "a"]
    assert await ids("problem=any") == ["d", "c"] and await ids("problem=error") == ["c"]
    assert await ids("problem=empty_output&feature=chat") == ["d"] and await ids("feature=tags") == ["e"]


async def test_overview_numbers(world: World) -> None:
    client = await world.sign_up("sam@example.com")
    await send(
        client, {"id": "a", "ts": ago(seconds=10), "latency_ms": 10},
        {"id": "b", "ts": ago(minutes=70), "status": "error"},
        {"id": "c", "ts": ago(hours=25)}, {"id": "d", "ts": ago(seconds=20), "model": "mystery", "latency_ms": 30},
        {"id": "e", "ts": ago(seconds=30), "output": "", "latency_ms": 20},
    )
    o = (await client.get(f"{BASE}/overview")).json()
    total = o["total"]
    assert (total["calls"], total["errors"], total["unpriced"], o["previous"]["calls"]) == (4, 1, 1, 1)
    assert total["check_failure_rate"] == pytest.approx(1 / 3)
    assert (total["p50_ms"], total["p95_ms"], total["tokens"]) == (20, 30, 440)
    assert float(total["cost_usd"]) == pytest.approx(3 * 0.0006)
    assert len(o["series"]) == 24 and (o["series"][-1]["calls"], o["series"][-2]["errors"]) == (3, 1)
    assert o["series"][0]["p50_ms"] is None
    assert [(m["name"], m["calls"]) for m in o["models"]] == [("claude-opus-5-6", 3), ("mystery", 1)]
    assert (await client.get(f"{BASE}/overview?feature=none")).json()["total"]["calls"] == 0


async def test_the_demo_incident_opens_alerts_that_resolve_later(world: World) -> None:
    client = await world.sign_up("sam@example.com")
    assert (await client.post(f"{BASE}/scan")).status_code == 409
    for _ in range(2):  # Loading it again changes nothing.
        assert (await client.post(f"{BASE}/demo")).status_code == 202
        await world.work()
    assert (await client.get(f"{BASE}/overview?hours=168")).json()["total"]["calls"] > 1500
    await send(client, {"id": "mine"})
    assert (await client.post(f"{BASE}/scan")).json()["status"] == "working"
    assert (await client.post(f"{BASE}/scan")).status_code == 409
    await world.work()
    scan = (await client.get(f"{BASE}/scan")).json()
    assert scan["status"] == "done" and len(scan["features"]) == 4
    alerts = (await client.get(f"{BASE}/alerts?active=true")).json()
    assert {(a["feature"], a["metric"]) for a in alerts} == {
        ("demo-ticket-tags", "check_failure_rate"), ("demo-support-chat", "latency_ms"),
    }
    url = f"{BASE}/alerts/{alerts[0]['id']}/acknowledge"
    answers = await asyncio.gather(*(client.post(url) for _ in range(3)))
    assert sorted(r.status_code for r in answers) == [200, 409, 409]
    assert (await client.get(f"{BASE}/alerts?limit=1&before={alerts[0]['id']}")).json()[0]["id"] == alerts[1]["id"]
    await client.post(f"{BASE}/scan")
    await world.work()
    assert len((await client.get(f"{BASE}/alerts")).json()) == 2  # Still the same two.
    assert (await client.delete(f"{BASE}/demo")).status_code == 204
    assert [t["id"] for t in (await client.get(f"{BASE}/traces")).json()] == ["mine"]
    await client.post(f"{BASE}/scan")
    await world.work()
    assert {a["status"] for a in (await client.get(f"{BASE}/alerts")).json()} == {"resolved"}


async def test_an_alert_stays_open_when_there_are_too_few_calls_to_tell(world: World) -> None:
    client = await world.sign_up("sam@example.com")
    await send(client, *({"id": f"slow{i}", "latency_ms": 30_000} for i in range(40)))
    await client.post(f"{BASE}/scan")
    await world.work()
    assert [a["metric"] for a in (await client.get(f"{BASE}/alerts?active=true")).json()] == ["latency_limit"]
    for i in range(20):
        await client.delete(f"{BASE}/traces/slow{i}")
    await client.post(f"{BASE}/scan")
    await world.work()
    assert len((await client.get(f"{BASE}/alerts?active=true")).json()) == 1
    await send(client, *({"id": f"fast{i}", "latency_ms": 10} for i in range(1000)))
    await client.post(f"{BASE}/scan")
    await world.work()
    assert (await client.get(f"{BASE}/alerts?active=true")).json() == []


async def test_upkeep_deletes_old_traces_and_keeps_itself_going(world: World) -> None:
    client = await world.sign_up("sam@example.com")
    first = await send(client, {"id": "old", "ts": ago(days=13)}, {"id": "ancient", "ts": ago(days=15)}, {"id": "new"})
    assert first == {"accepted": 2, "duplicates": 0, "expired": 1}
    async with world.services.database.transaction() as db:
        org = (await (await db.execute("SELECT id FROM organizations")).fetchone())["id"]
    async with world.services.database.transaction(org) as db:
        await db.execute("UPDATE llm_observability_traces SET ts = now() - interval '15 days' WHERE id = 'old'")
    await world.work()
    assert len((await client.get(f"{BASE}/traces")).json()) == 2  # Not due yet.

    async def waiting() -> list[int]:
        async with world.services.database.transaction() as db:
            rows = await db.execute("SELECT payload FROM jobs WHERE kind = %s AND run_at > now()", (UPKEEP_JOB,))
            return [r["payload"]["run"] for r in await rows.fetchall()]

    async with world.services.database.transaction() as db:  # The same run twice, as after a crash.
        await db.execute("INSERT INTO jobs (kind, payload, org_id) SELECT kind, payload, org_id FROM jobs")
    await make_due(world)
    await world.work()
    assert [t["id"] for t in (await client.get(f"{BASE}/traces")).json()] == ["new"]
    row = await project(world)
    assert row and (row["traces"], row["scan_status"]) == (1, "done") and await waiting() == [1]
    await client.delete(f"{BASE}/traces/new")
    await make_due(world)
    await world.work()
    assert await project(world) is None and await waiting() == []
    await send(client, {"id": "again"})
    assert await waiting() == [0]


async def test_judge_feedback_and_agreement(world: World) -> None:
    client = await world.sign_up("sam@example.com")
    await send(client, {}, {"id": "failed", "status": "error"}, {"id": "long", "input": "x" * 200_001})
    url = f"{BASE}/traces/a1"
    world.model.answers = [PASS, PASS | {"quote": "words nobody wrote"}, Unavailable("The AI service is busy.")]
    for _ in range(4):
        started = await client.post(f"{url}/judgements", json={"criterion": "is polite"})
        assert started.status_code == 202 and started.json()["status"] == "working"
        await world.work()
    judged = (await client.get(url)).json()["judgements"][::-1]
    assert [(j["status"], j["passed"]) for j in judged] == [
        ("done", True), ("done", None), ("failed", None), ("failed", None),
    ]
    assert "not in the output" in judged[1]["problem"] and "busy" in judged[2]["problem"]
    assert "not switched on" in judged[3]["problem"]
    given = await client.put(f"{url}/feedback", json={"good": False, "note": "mail bo@example.com"})
    assert (given.json()["human_note"], given.json()["human_by"]) == ("mail [EMAIL]", "sam@example.com")
    kept = (await client.put(f"{url}/feedback", json={"good": False})).json()
    assert kept["human_note"] == "mail [EMAIL]"
    assert (await client.get(f"{BASE}/agreement")).json() == {"n": 1, "agreement": 0, "kappa": 0}
    for bad in ("failed", "long"):
        assert (await client.post(f"{BASE}/traces/{bad}/judgements", json={})).status_code == 422


async def test_judging_a_sample(world: World) -> None:
    client = await world.sign_up("sam@example.com")
    assert (await client.post(f"{BASE}/samples", json={})).status_code == 422
    await send(client, *({"id": f"t{i}"} for i in range(5)), {"id": "failed", "status": "error"})
    world.model.answers = [PASS, PASS | {"passed": False}, PASS | {"quote": "invented words"}]
    started = (await client.post(f"{BASE}/samples", json={"n": 4, "feature": "chat"})).json()
    assert (started["available"], started["judged"]) == (5, 4)
    await world.work()
    result = (await client.get(f"{BASE}/samples/{started['id']}")).json()
    assert (result["working"], result["judged"], result["rejected"], result["failed"]) == (0, 3, 1, 1)
    assert result["pass_rate"] == 0.5 and len(result["results"]) == 4


async def test_replay(world: World) -> None:
    client = await world.sign_up("sam@example.com")
    await send(client, {"output": "Sure! {}", "expects": "json"}, {"id": "bare", "system": ""})
    url = f"{BASE}/traces/a1"
    world.model.answers = [{"output": "{}"}]
    assert (await client.post(f"{url}/replays", json={"system": "JSON only."})).status_code == 202
    await world.work()
    await client.post(f"{url}/replays", json={})
    await world.work()
    failed, done = (await client.get(url)).json()["replays"]
    assert (done["status"], done["fixed"], done["broken"]) == ("done", ["invalid_json"], [])
    assert done["system"] == "JSON only."
    assert done["model"] == world.services.settings.claude_model
    assert failed["status"] == "failed" and "not switched on" in failed["problem"] and failed["output"] == ""
    assert (await client.post(f"{BASE}/traces/bare/replays", json={})).status_code == 422


async def test_a_job_that_keeps_failing_is_reported(world: World, monkeypatch: pytest.MonkeyPatch) -> None:
    client = await world.sign_up("sam@example.com")
    await send(client, {})
    world.model.answers = [RuntimeError("bug")] * MAX_ATTEMPTS
    await client.post(f"{BASE}/traces/a1/judgements", json={})
    for _ in range(MAX_ATTEMPTS):
        await world.work()
        async with world.services.database.transaction() as db:
            await db.execute("UPDATE jobs SET run_at = now() WHERE failed_at IS NULL AND attempts > 0")
    judgement = (await client.get(f"{BASE}/traces/a1")).json()["judgements"][0]
    assert judgement["status"] == "failed" and "app failed" in judgement["problem"]


async def test_a_stale_scan_changes_nothing(world: World) -> None:
    client = await world.sign_up("sam@example.com")
    await send(client, {})
    async with world.services.database.transaction() as db:
        org = (await (await db.execute("SELECT id FROM organizations")).fetchone())["id"]
    await client.post(f"{BASE}/scan")
    await Scanning(PostgresObservabilityUnits(world.services.database), load_drift_rules()).run(org, 7)
    assert (await client.get(f"{BASE}/scan")).json()["status"] == "working"


async def test_the_plan_limits_storage(world: World) -> None:
    client = await world.sign_up("sam@example.com")
    await send(client, {})
    async with world.services.database.transaction() as db:
        org = (await (await db.execute("SELECT id FROM organizations")).fetchone())["id"]
    async with world.services.database.transaction(org) as db:
        await db.execute("UPDATE llm_observability_projects SET bytes = 49_998_000")
    batches = [{"traces": [CALL | {"id": f"t{i}"}]} for i in range(4)]
    answers = await asyncio.gather(*(client.post(f"{BASE}/traces", json=b) for b in batches))
    assert sorted(r.status_code for r in answers) == [202, 402, 402, 402]
    assert len((await client.get(f"{BASE}/traces")).json()) == 2
    for path in ("traces/a1/judgements", "traces/a1/replays", "demo"):
        assert (await client.post(f"{BASE}/{path}", json={})).status_code == 402


async def test_customers_cannot_reach_each_other(world: World) -> None:
    ann, bob = await world.sign_up("ann@example.com"), await world.sign_up("bob@example.com")
    await ann.post(f"{BASE}/demo")
    await world.work()
    await send(ann, {})
    sample = (await ann.post(f"{BASE}/samples", json={"n": 1})).json()["id"]
    await ann.post(f"{BASE}/scan")
    await world.work()
    alert = (await ann.get(f"{BASE}/alerts")).json()[0]["id"]
    url = f"{BASE}/traces/a1"
    attempts = [
        bob.get(url), bob.delete(url), bob.put(f"{url}/feedback", json={"good": True}),
        bob.post(f"{url}/judgements", json={}), bob.post(f"{url}/replays", json={}),
        bob.get(f"{BASE}/samples/{sample}"), bob.post(f"{BASE}/alerts/{alert}/acknowledge"),
    ]
    assert [r.status_code for r in await asyncio.gather(*attempts)] == [404] * len(attempts)
    for path in ("traces", "alerts", "features", "traces?before=a1"):
        assert (await bob.get(f"{BASE}/{path}")).json() == []
    assert (await bob.get(f"{BASE}/overview")).json()["total"]["calls"] == 0
    assert (await send(bob, {"output": "Bob's"}))["accepted"] == 1  # The same id belongs to each customer.
    assert (await ann.get(url)).json()["output"] == "Hello"


async def test_the_database_itself_separates_customers(world: World) -> None:
    client = await world.sign_up("sam@example.com")
    await client.post(f"{BASE}/demo")
    await world.work()
    await client.post(f"{BASE}/traces/demo-00001/replays", json={})
    await client.post(f"{BASE}/samples", json={"n": 1})
    await client.post(f"{BASE}/scan")
    await world.work()
    tables = [f"llm_observability_{t}" for t in ("projects", "traces", "judgements", "replays", "alerts")]
    async with world.services.database.transaction() as db:
        org = (await (await db.execute("SELECT id FROM organizations")).fetchone())["id"]
        for table in tables:
            assert (await (await db.execute(f"SELECT count(*) AS n FROM {table}")).fetchone())["n"] == 0
    async with world.services.database.transaction(org) as db:
        for table in tables:
            assert (await (await db.execute(f"SELECT count(*) AS n FROM {table}")).fetchone())["n"] > 0, table
