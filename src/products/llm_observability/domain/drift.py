"""Compares recent calls of one feature with the time before. A finding needs statistical evidence and a
change that is large enough to matter."""

from __future__ import annotations

from collections import Counter
from collections.abc import Callable, Iterator, Mapping, Sequence
from dataclasses import dataclass, field
from math import ceil, erfc, exp, log, sqrt
from statistics import median
from typing import Any

TESTS_PER_FEATURE = 5
type Call = Mapping[str, Any]


@dataclass(frozen=True)
class DriftRules:
    alpha: float
    min_samples: int
    min_rate_change: float
    min_median_shift: float
    psi_limit: float
    max_error_rate: float
    max_p95_latency_ms: float


@dataclass(frozen=True)
class Window:
    calls: int
    sample: Sequence[Call]  # All calls, or a random part of them if there are many.

    @property
    def successful(self) -> list[Call]:
        return [c for c in self.sample if c["status"] == "ok"]


@dataclass(frozen=True)
class Finding:
    feature: str
    metric: str
    message: str
    p_value: float | None = None


@dataclass(frozen=True)
class FeatureDrift:
    feature: str
    baseline_calls: int
    recent_calls: int
    findings: list[Finding] = field(default_factory=list)
    skipped: str = ""


def percentile(values: Sequence[float], q: float) -> float | None:
    """Nearest rank: always a value that really happened."""
    return sorted(values)[max(0, ceil(q * len(values)) - 1)] if values else None


def rate_p_value(bad_a: int, n_a: int, bad_b: int, n_b: int) -> float:
    """One-sided two-proportion z-test: did the rate rise from a to b?"""
    pooled = (bad_a + bad_b) / (n_a + n_b)
    error = sqrt(pooled * (1 - pooled) * (1 / n_a + 1 / n_b))
    return erfc((bad_b / n_b - bad_a / n_a) / error / sqrt(2)) / 2 if error else 1.0


def ks_p_value(a: Sequence[float], b: Sequence[float]) -> float:
    """Two-sample Kolmogorov-Smirnov test, asymptotic p-value."""
    xs, ys = sorted(a), sorted(b)
    i = j = 0
    distance = 0.0
    while i < len(xs) and j < len(ys):
        value = min(xs[i], ys[j])
        while i < len(xs) and xs[i] == value:
            i += 1
        while j < len(ys) and ys[j] == value:
            j += 1
        distance = max(distance, abs(i / len(xs) - j / len(ys)))
    n = sqrt(len(xs) * len(ys) / (len(xs) + len(ys)))
    scaled = (n + 0.12 + 0.11 / n) * distance
    if scaled < 0.3:  # The series does not converge here, and the p-value is 1.
        return 1.0
    series = sum((-1) ** (k - 1) * exp(-2 * (k * scaled) ** 2) for k in range(1, 101))
    return min(1.0, max(0.0, 2 * series))


def psi(a: Counter[str], b: Counter[str]) -> float:
    """Population stability index over categories, smoothed so that a new category stays finite."""
    keys = a.keys() | b.keys()
    total_a, total_b = a.total() + 0.5 * len(keys), b.total() + 0.5 * len(keys)
    shares = [((a[k] + 0.5) / total_a, (b[k] + 0.5) / total_b) for k in keys]
    return sum((y - x) * log(y / x) for x, y in shares)


def compare(
    feature: str, before: Window, after: Window, rules: DriftRules, tests: int = TESTS_PER_FEATURE
) -> FeatureDrift:
    """`tests` is how many tests share the accepted share of false alarms (Bonferroni)."""
    found = [Finding(feature, *f) for f in _limits(after, rules)]
    skipped = ""
    if min(len(before.sample), len(after.sample)) < rules.min_samples:
        skipped = f"Drift needs {rules.min_samples} calls in each window"
    else:
        alpha = rules.alpha / tests
        for check in (_rates, _distributions):
            found += [Finding(feature, *f) for f in check(before, after, rules, alpha)]
        found += [Finding(feature, *f) for f in _model_mix(before, after, rules)]
    return FeatureDrift(feature, before.calls, after.calls, found, skipped)


def _limits(after: Window, rules: DriftRules) -> Iterator[tuple[str, str]]:
    """Fixed limits, which need no baseline."""
    if len(after.sample) < rules.min_samples:
        return
    successful = after.successful
    rate = 1 - len(successful) / len(after.sample)
    if rate > rules.max_error_rate:
        yield "error_limit", f"Error rate is {rate:.0%}, above the limit of {rules.max_error_rate:.0%}"
    p95 = percentile([c["latency_ms"] for c in successful], 0.95)
    if p95 is not None and p95 > rules.max_p95_latency_ms:
        limit = rules.max_p95_latency_ms / 1000
        yield "latency_limit", f"p95 latency is {p95 / 1000:.1f} s, above the limit of {limit:.1f} s"


def _rates(before: Window, after: Window, rules: DriftRules, alpha: float) -> Iterator[tuple[str, str, float]]:
    def failed(call: Call) -> bool:
        return call["status"] == "error"

    def low_quality(call: Call) -> bool:
        return bool(call["failed"])

    measures: list[tuple[str, str, Sequence[Call], Sequence[Call], Callable[[Call], bool]]] = [
        ("error_rate", "Error rate", before.sample, after.sample, failed),
        ("check_failure_rate", "Failed quality checks", before.successful, after.successful, low_quality),
    ]
    for metric, name, a, b, bad in measures:
        if min(len(a), len(b)) < rules.min_samples:
            continue
        bad_a, bad_b = sum(map(bad, a)), sum(map(bad, b))
        rate_a, rate_b = bad_a / len(a), bad_b / len(b)
        p = rate_p_value(bad_a, len(a), bad_b, len(b))
        if p < alpha and rate_b - rate_a >= rules.min_rate_change:
            yield metric, f"{name} rose from {rate_a:.1%} to {rate_b:.1%}", p


def _distributions(before: Window, after: Window, rules: DriftRules, alpha: float) -> Iterator[tuple[str, str, float]]:
    ok_a, ok_b = before.successful, after.successful
    if min(len(ok_a), len(ok_b)) < rules.min_samples:
        return
    for metric, name, unit in (
        ("latency_ms", "Latency", "ms"), ("output_tokens", "Output length", "tokens"),
        ("prompt_tokens", "Prompt length", "tokens"),
    ):
        a, b = [c[metric] for c in ok_a], [c[metric] for c in ok_b]
        old, new = median(a), median(b)
        shift = (new - old) / old if old else float(new > 0)
        size = shift if metric == "latency_ms" else abs(shift)  # Faster answers are good news.
        p = ks_p_value(a, b)
        if p < alpha and size >= rules.min_median_shift:
            yield metric, f"{name} median moved from {old:,.0f} to {new:,.0f} {unit} ({shift:+.0%})", p


def _model_mix(before: Window, after: Window, rules: DriftRules) -> Iterator[tuple[str, str]]:
    a, b = Counter(c["model"] for c in before.sample), Counter(c["model"] for c in after.sample)
    score = psi(a, b)
    if score > rules.psi_limit:
        old, new = a.most_common(1)[0][0], b.most_common(1)[0][0]
        yield "model_mix", f"Model mix changed (PSI {score:.2f}): mostly {old} before, {new} now"
