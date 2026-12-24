"""Turns a call that arrived into the row that is kept. The original text goes no further than this."""

from __future__ import annotations

from typing import Any

from .checks import run_checks
from .pricing import PriceTable
from .redaction import redact
from .traces import ROW_BYTES, NewTrace

TEXTS = ("system", "input", "output", "error")


def prepare(trace: NewTrace, prices: PriceTable) -> dict[str, Any]:
    # Checks see the original, because masking a number can break valid JSON.
    checks = run_checks(trace.system, trace.output, trace.stop_reason, trace.expects) if trace.status == "ok" else {}
    cost, cost_note = prices.cost(trace)
    row = trace.model_dump() | {
        name: redact(getattr(trace, name)) for name in (*TEXTS, "session_id", "prompt_version")
    }
    row["metadata"] = {redact(k): redact(v) if isinstance(v, str) else v for k, v in trace.metadata.items()}
    size = ROW_BYTES + sum(len(row[name].encode()) for name in TEXTS) + len(str(row["metadata"]))
    return row | {
        "checks": {name: redact(why) for name, why in checks.items()}, "cost_usd": cost, "cost_note": cost_note,
        "size": size,
    }
