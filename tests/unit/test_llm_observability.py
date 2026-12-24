import json
import random
import time
from collections import Counter
from collections.abc import Callable
from datetime import UTC, datetime, timedelta
from decimal import Decimal
from email.message import Message
from pathlib import Path
from typing import Any
from urllib.error import HTTPError

import pytest
from pydantic import ValidationError

from products.llm_observability.domain.checks import run_checks
from products.llm_observability.domain.drift import Window, compare, ks_p_value, percentile, psi, rate_p_value
from products.llm_observability.domain.evaluation import Verdict, compare_outputs, verify, word_diff
from products.llm_observability.domain.intake import prepare
from products.llm_observability.domain.metrics import Period, agreement
from products.llm_observability.domain.pricing import Price, PriceTable
from products.llm_observability.domain.redaction import redact
from products.llm_observability.domain.traces import NewTrace
from products.llm_observability.module import load_drift_rules, load_prices
from products.llm_observability.web import tracer as client
from products.llm_observability.web.tracer import Tracer

PRICES, RULES = load_prices(), load_drift_rules()
CASES = Path(__file__).parents[1]


def make(**values: Any) -> NewTrace:
    base = {"id": "t1", "feature": "chat", "model": "claude-opus-5-6", "output": "Hello there", "latency_ms": 100}
    return NewTrace.model_validate(base | values)


def test_cost_and_unknown_prices() -> None:
    million = dict.fromkeys(("input_tokens", "cache_read_input_tokens", "cache_creation_input_tokens"), 1_000_000)
    assert PRICES.cost(make(output_tokens=100_000, **million)) == (Decimal("11.2"), "")
    assert PRICES.cost(make(model="mystery"))[0] is None
    haiku = "claude-haiku-5-5"
    assert PRICES.cost(make(model=haiku, cache_read_input_tokens=100_000)) == (Decimal("0.001"), "")
    blank = PriceTable({"m": dict.fromkeys(Price.__dataclass_fields__) | {"input": Decimal(1)}})
    assert blank.cost(make(model="m", cache_read_input_tokens=10)) == (None, "cache read price is blank")
    assert PRICES.cost(make(model=haiku, input_tokens=100_001))[0] is None


@pytest.mark.parametrize("secret", [
    "bo@example.com", "sk-ant-abcdefghijklmnop1234", "sk_live_abcdefghijklmnop1234", "4111 1111 1111 1111",
    "4111111111111111", "3782-822463-10005", "github_pat_" + "a1B2" * 10,
])
@pytest.mark.parametrize("text", ["{}", "12 {} 34", "order 1234 {}, thanks"])
def test_secrets_are_masked_wherever_they_stand(secret: str, text: str) -> None:
    masked = redact(text.format(secret))
    assert secret not in masked and masked in {text.format(f"[{kind}]") for kind in ("EMAIL", "KEY", "CARD")}


def test_other_numbers_stay() -> None:
    assert redact("order 1234567890123, 12:30, 3.14") == "order 1234567890123, 12:30, 3.14"


@pytest.mark.parametrize("output,stop,expects,names", [
    ("fine", "end_turn", "text", set()),
    ("", "end_turn", "text", {"empty_output"}),
    ("", "refusal", "text", {"refusal"}),
    ("I can’t help with that.", "end_turn", "text", {"refusal"}),
    ("```json\n{}\n```", "end_turn", "json", {"invalid_json"}),
    ("half", "max_tokens", "text", {"truncated"}),
    ("I'm sorry about the wait. It shipped.", "end_turn", "text", set()),
    ("[" * 100_000, "end_turn", "json", {"invalid_json"}),
    ("1" * 5_000, "end_turn", "json", set()),
])
def test_checks(output: str, stop: str, expects: str, names: set[str]) -> None:
    assert run_checks("s", output, stop, expects).keys() == names


def test_masking_cannot_break_a_json_check() -> None:
    trace = make(output='{"card": 4111111111111111}', expects="json", metadata={"a@b.example": "c@d.example"})
    row = prepare(trace, PRICES)
    assert row["output"] == '{"card": [CARD]}' and row["checks"] == {} and row["metadata"] == {"[EMAIL]": "[EMAIL]"}


def test_failed_calls_are_not_quality_checked() -> None:
    assert prepare(make(output="", status="error", error="boom"), PRICES)["checks"] == {}


@pytest.mark.parametrize("bad", [
    {"id": "has space"}, {"id": ".."}, {"latency_ms": -1}, {"latency_ms": float("nan")}, {"input_tokens": -5},
    {"ts": "0001-01-01T00:00:00+14:00"}, {"ts": (datetime.now(UTC) + timedelta(days=3)).isoformat()},
    {"metadata": {"a": float("inf")}}, {"metadata": {"a": 10**400}}, {"metadata": {str(i): i for i in range(51)}},
])
def test_trace_validation(bad: dict[str, Any]) -> None:
    with pytest.raises(ValidationError):
        make(**bad)


def test_characters_that_cannot_be_stored_are_replaced() -> None:
    assert make(input="a\x00b\ud800c").input == "a\ufffdb\ufffdc"


def test_percentile_is_a_real_value() -> None:
    assert (percentile([3, 1, 2, 4], 0.5), percentile([1, 2], 0.95), percentile([], 0.5)) == (2, 2, None)


def test_periods_have_whole_steps() -> None:
    now = datetime.now(UTC)
    assert [len(Period(now, h).steps) for h in (24, 168, 720)] == [24, 28, 30]
    assert Period(now, 50).steps[0] <= Period(now, 50).start


def test_agreement_kappa() -> None:
    assert agreement({}).kappa is None
    assert agreement({(True, True): 1, (False, False): 1}).kappa == 1
    assert agreement({(h, j): 1 for h in (True, False) for j in (True, False)}).kappa == 0


def test_statistics() -> None:
    assert rate_p_value(2, 100, 20, 100) < 0.001 and rate_p_value(20, 100, 2, 100) > 0.99
    assert rate_p_value(0, 10, 0, 10) == 1
    values = [float(i) for i in range(200)]
    assert ks_p_value(values, values) == 1 and ks_p_value(values, [v + 100 for v in values]) < 1e-10
    assert psi(Counter(a=50, b=50), Counter(a=50, b=50)) == 0 and psi(Counter(a=100), Counter(b=100)) > 1


def test_small_windows_never_claim_drift() -> None:
    call = {"status": "ok", "failed": False, "latency_ms": 10, "output_tokens": 5, "prompt_tokens": 5, "model": "m"}
    result = compare("f", Window(100, [call] * 100), Window(5, [call | {"latency_ms": 9000}] * 5), RULES)
    assert not result.findings and "needs 30" in result.skipped


def test_a_verdict_with_an_invented_quote_never_counts() -> None:
    invented = verify(Verdict(passed=True, quote="words nobody wrote", reason="fine"), "Hello there")
    assert invented.passed is None and invented.problem
    assert verify(Verdict(passed=True, quote=" ", reason=""), "Hello").passed is None
    good = verify(Verdict(passed=False, quote="hello  THERE", reason="r"), "Hello there")
    assert good.passed is False and not good.problem


def test_replay_compares_checks_and_text() -> None:
    old = "Sure! {}"
    result = compare_outputs("JSON only.", "json", old, run_checks("", old, "", "json"), "{}")
    assert (result.fixed, result.broken) == (["invalid_json"], [])
    for old, new in (("a b c", "a x c"), ("  a\n\nb", " c "), ("", "new")):
        parts = word_diff(old, new)
        assert "".join(p["text"] for p in parts if p["op"] != "removed") == new
        assert "".join(p["text"] for p in parts if p["op"] != "added") == old


HOSTILE: dict[str, Callable[[], object]] = {
    "email dots": lambda: redact("a." * 200_000),
    "email domains": lambda: redact("a@b." + "-" * 400_000),
    "digits": lambda: redact("1 " * 200_000),
    "words": lambda: run_checks("a " * 200_000, "a " * 200_000),
    "refusal": lambda: run_checks("", "!" * 400_000),
    "diff": lambda: word_diff("a b " * 5_000, "b a " * 5_000),
}


@pytest.mark.parametrize("name", HOSTILE)
def test_hostile_texts_take_linear_time(name: str) -> None:
    started = time.process_time()
    HOSTILE[name]()
    assert time.process_time() - started < 3


def test_checks_on_labelled_outputs() -> None:
    counts: Counter[str] = Counter()
    for line in (CASES / "llm_observability_checks.jsonl").read_text().splitlines():
        case = json.loads(line)
        got = set(run_checks(case["system"], case["output"], case["stop_reason"], case["expects"]))
        want = set(case["should_fail"])
        counts.update(hit=len(got & want), extra=len(got - want), missed=len(want - got))
    print(f"checks on labelled outputs: {dict(counts)}")
    assert counts["extra"] == 0 and counts["hit"] / (counts["hit"] + counts["missed"]) >= 0.8


def window(rng: random.Random, n: int, change: dict[str, Any]) -> Window:
    return Window(n, [{
        "status": "error" if rng.random() < change.get("error", 0.02) else "ok",
        "failed": rng.random() < change.get("fail", 0.03),
        "latency_ms": rng.lognormvariate(7, 0.4) * change.get("latency", 1),
        "output_tokens": round(rng.lognormvariate(5, 0.4) * change.get("output", 1)),
        "prompt_tokens": round(rng.lognormvariate(6, 0.4)), "model": change.get("model", "model-a"),
    } for _ in range(n)])


@pytest.mark.parametrize(
    "case", json.loads((CASES / "llm_observability_drift.json").read_text())["cases"], ids=lambda c: c["name"]
)
def test_drift_on_simulated_traffic(case: dict[str, Any]) -> None:
    runs, right, false_alarms = 10, 0, 0
    for seed in range(runs):
        rng = random.Random(f"{case['name']}-{seed}")
        before, after = window(rng, 700, case["before"]), window(rng, case.get("n_after", 150), case["after"])
        found = {f.metric for f in compare("f", before, after, RULES).findings if not f.metric.endswith("_limit")}
        right += case["label"] in found if case["label"] else not found
        false_alarms += bool(found - {case["label"]})
    print(f"{case['name']}: right in {right} of {runs} runs, another alert in {false_alarms}")
    assert false_alarms <= 1
    if "low traffic" not in case["name"]:
        assert right >= 8


def test_tracer_batches_and_never_hides_errors_of_the_app() -> None:
    sent: list[dict[str, Any]] = []
    tracer = Tracer("http://unused", "key", send=lambda body: sent.extend(json.loads(body)["traces"]))
    with pytest.raises(RuntimeError), tracer.trace(feature="f", model="m"):
        raise RuntimeError("app bug")
    for _ in range(3):
        with tracer.trace(feature="f", model="m", input="x" * 3_000_000) as trace:
            trace.set(output="ok")
    assert tracer.flush() and tracer.dropped == 0
    assert "app bug" in sent[0]["error"] and [NewTrace.model_validate(t).status for t in sent] == ["error"] + ["ok"] * 3


def test_tracer_survives_an_outage(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(client, "WAITS", (0.01,))

    def down(_: bytes) -> None:
        raise OSError("refused")

    tracer = Tracer("http://unused", "key", send=down)
    with tracer.trace(feature="f", model="m"):
        pass
    with tracer.trace(feature="f", model="m") as trace:
        trace.set(metadata=object())
    assert tracer.flush(5) and tracer.dropped == 2


def refusal(code: int, **headers: str) -> HTTPError:
    message = Message()
    for name, value in headers.items():
        message[name.replace("_", "-")] = value
    return HTTPError("http://unused", code, "refused", message, None)


def test_tracer_drops_only_the_trace_that_is_refused() -> None:
    sent: list[str] = []

    def send(body: bytes) -> None:
        features = [t["feature"] for t in json.loads(body)["traces"]]
        if "bad" in features:
            raise refusal(422)
        sent.extend(features)

    tracer = Tracer("http://unused", "key", send=send)
    tracer._deliver([json.dumps({"feature": name}).encode() for name in ("a", "b", "bad", "c", "d")])
    assert (sent, tracer.dropped) == (["a", "b", "c", "d"], 1)


def test_tracer_waits_as_long_as_the_service_asks(monkeypatch: pytest.MonkeyPatch) -> None:
    waits: list[float] = []
    monkeypatch.setattr(client.time, "sleep", waits.append)
    answers: list[HTTPError | None] = [refusal(429, Retry_After="42"), refusal(429, Retry_After="9000"), None]

    def send(_: bytes) -> None:
        if error := answers.pop(0):
            raise error

    tracer = Tracer("http://unused", "key", send=send)
    tracer._deliver([b"{}"])
    assert (waits, tracer.dropped) == ([42, 60], 0)
