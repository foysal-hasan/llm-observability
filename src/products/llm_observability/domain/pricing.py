"""What a logged call cost the customer. A missing price gives an unknown cost, never zero."""

from __future__ import annotations

from collections.abc import Mapping
from dataclasses import dataclass
from decimal import Decimal
from typing import Any

from .traces import NewTrace

MILLION = 1_000_000


@dataclass(frozen=True)
class Price:
    """US dollars per million tokens."""

    input: Decimal | None
    output: Decimal | None
    cache_read: Decimal | None
    cache_write_5m_multiplier: Decimal | None
    max_prompt_tokens: int | None
    min_cacheable_tokens: int | None

    @property
    def cache_write(self) -> Decimal | None:
        if self.input is None or self.cache_write_5m_multiplier is None:
            return None
        return self.input * self.cache_write_5m_multiplier


class PriceTable:
    def __init__(self, models: Mapping[str, Mapping[str, Any]]):
        self._prices = {name: Price(**price) for name, price in models.items()}

    def cost(self, trace: NewTrace) -> tuple[Decimal | None, str]:
        """The cost in dollars, or None and the reason."""
        price = self._prices.get(trace.model)
        if price is None:
            return None, f"no price for {trace.model}"
        if price.max_prompt_tokens and trace.prompt_tokens > price.max_prompt_tokens:
            return None, f"no price for prompts above {price.max_prompt_tokens:,} tokens"
        total = Decimal(0)
        for name, tokens, rate in (
            ("input", trace.input_tokens, price.input),
            ("output", trace.output_tokens, price.output),
            ("cache read", trace.cache_read_input_tokens, price.cache_read),
            ("cache write", trace.cache_creation_input_tokens, price.cache_write),
        ):
            if tokens and rate is None:
                return None, f"{name} price is blank"
            total += tokens * (rate or 0)
        return total / MILLION, ""
