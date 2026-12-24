"""Numbers for the dashboard. The totals themselves are calculated in SQL."""

from __future__ import annotations

from collections.abc import Mapping, Sequence
from dataclasses import dataclass
from datetime import datetime, timedelta
from decimal import Decimal
from math import ceil


@dataclass(frozen=True)
class Stats:
    calls: int = 0
    errors: int = 0
    failed_checks: int = 0
    cost_usd: Decimal = Decimal(0)
    unpriced: int = 0
    p50_ms: float | None = None
    p95_ms: float | None = None
    p99_ms: float | None = None
    tokens: int = 0

    @property
    def error_rate(self) -> float | None:
        return self.errors / self.calls if self.calls else None

    @property
    def check_failure_rate(self) -> float | None:
        """Among successful calls, because failed calls are not checked."""
        successful = self.calls - self.errors
        return self.failed_checks / successful if successful else None


@dataclass(frozen=True)
class Period:
    """A time range in equal steps. The first step may start before the range."""

    end: datetime
    hours: int

    @property
    def start(self) -> datetime:
        return self.end - timedelta(hours=self.hours)

    @property
    def step_hours(self) -> int:
        return 1 if self.hours <= 48 else 6 if self.hours <= 24 * 14 else 24

    @property
    def steps(self) -> list[datetime]:
        count, step = ceil(self.hours / self.step_hours), timedelta(hours=self.step_hours)
        return [self.end - step * (count - i) for i in range(count)]


@dataclass(frozen=True)
class Totals:
    total: Stats
    by_step: Mapping[int, Stats]
    by_feature: Sequence[tuple[str, Stats]]
    by_model: Sequence[tuple[str, Stats]]


@dataclass(frozen=True)
class Overview:
    period: Period
    current: Totals
    previous: Stats


@dataclass(frozen=True)
class Agreement:
    n: int
    agreement: float | None
    kappa: float | None


def agreement(pairs: Mapping[tuple[bool, bool], int]) -> Agreement:
    """Compares the AI judge with people, from counts of (human, judge). Kappa removes agreement by chance."""
    n = sum(pairs.values())
    if not n:
        return Agreement(0, None, None)
    same = sum(count for (human, judge), count in pairs.items() if human == judge) / n
    human_yes = sum(count for (human, _), count in pairs.items() if human) / n
    judge_yes = sum(count for (_, judge), count in pairs.items() if judge) / n
    chance = human_yes * judge_yes + (1 - human_yes) * (1 - judge_yes)
    return Agreement(n, same, (same - chance) / (1 - chance) if chance < 1 else None)
