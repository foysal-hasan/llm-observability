"""Invented traffic for trying the product. Every trace is marked synthetic, and its id starts with demo-."""

from __future__ import annotations

import json
import random
from datetime import datetime, timedelta
from typing import Any

from .traces import NewTrace

DEMO_PREFIX = "demo-"
DEMO_BYTES = 4_000_000  # About what the demo needs.
DAYS = 8
INCIDENT_HOURS = 20
CHAT = (
    "You are a support assistant for a synthetic shop. Answer in at most three sentences and never promise a refund."
)
TAGS = 'Classify the ticket. Reply with JSON only: {"category": "billing" | "delivery" | "account"}.'
SUMMARY = "Summarise the document in three short sentences for a busy reader."
NOTES = "Synthetic meeting notes: the team moved the launch to May, hired a tester and cut the travel budget."
QUESTIONS = [
    ("Where is my parcel?", "Your parcel is with the carrier. Tracking updates once a day.", "delivery"),
    ("I was charged twice.", "I am sorry about that. A colleague will review the charge.", "billing"),
    ("How do I change my password?", "Open Settings, choose Security, then Change password.", "account"),
    ("Can I change the delivery address?",
     "Yes, as long as the parcel has not shipped. Open the order and choose Edit.", "delivery"),
]


def demo_traces(now: datetime, seed: int = 11) -> list[NewTrace]:
    """Steady traffic, then an incident: broken JSON in one feature and slow replies in another."""
    rng = random.Random(seed)  # noqa: S311
    calls: list[dict[str, Any]] = []
    for hour in range(DAYS * 24):
        incident = hour < INCIDENT_HOURS
        made = [_chat(rng, incident) for _ in range(rng.randint(3, 7))]
        made += [_tags(rng, incident) for _ in range(rng.randint(4, 9))]
        made += [_summary(rng) for _ in range(rng.randint(1, 3))]
        calls += [call | {"ts": now - timedelta(hours=hour + rng.random())} for call in made]
    metadata: dict[str, Any] = {"synthetic": True}
    return [NewTrace(id=f"{DEMO_PREFIX}{n:05d}", metadata=metadata, **call) for n, call in enumerate(calls)]


def _chat(rng: random.Random, incident: bool) -> dict[str, Any]:
    question, answer, _ = rng.choice(QUESTIONS)
    call: dict[str, Any] = {
        "feature": "demo-support-chat", "model": "claude-opus-5-6", "prompt_version": "v4", "system": CHAT,
        "input": question, "input_tokens": rng.randint(300, 1500), "cache_read_input_tokens": 2200,
        "latency_ms": rng.lognormvariate(7.5, 0.35) * (2.4 if incident else 1),
    }
    if rng.random() < 0.012:
        return call | {"status": "error", "error": "overloaded_error (synthetic)"}
    return call | {"output": answer, "output_tokens": rng.randint(40, 140), "stop_reason": "end_turn"}


def _tags(rng: random.Random, incident: bool) -> dict[str, Any]:
    question, _, category = rng.choice(QUESTIONS)
    output = json.dumps({"category": category})
    if rng.random() < (0.3 if incident else 0.01):
        output = "Sure! Here is the category:\n" + output
    return {
        "feature": "demo-ticket-tags", "model": "claude-haiku-5-5", "prompt_version": "v3" if incident else "v2",
        "system": TAGS, "input": question, "output": output, "input_tokens": rng.randint(120, 260),
        "output_tokens": rng.randint(8, 24), "latency_ms": rng.lognormvariate(6.1, 0.3), "stop_reason": "end_turn",
        "expects": "json",
    }


def _summary(rng: random.Random) -> dict[str, Any]:
    cut = rng.random() < 0.03
    return {
        "feature": "demo-doc-summary", "model": "claude-sonnet-5-6", "prompt_version": "v1", "system": SUMMARY,
        "input": NOTES,
        "output": "The launch moved to May. The team hired a tester." + ("" if cut else " The travel budget was cut."),
        "input_tokens": rng.randint(2000, 9000), "output_tokens": rng.randint(60, 160),
        "latency_ms": rng.lognormvariate(7.9, 0.3), "stop_reason": "max_tokens" if cut else "end_turn",
    }
