"""Masks common secrets and personal data before anything is stored. It works by pattern, so it cannot
catch everything. Texts can be long and hostile, so no pattern may go over the same text twice."""

from __future__ import annotations

import re

PATTERNS = [
    ("KEY", re.compile(
        r"\b(?:sk|pk|rk)[-_][A-Za-z0-9_-]{16,}|\bAKIA[0-9A-Z]{16}\b|\bgh[pousr]_[A-Za-z0-9]{30,}"
        r"|\bgithub_pat_[A-Za-z0-9_]{30,}|\bxox[abprs]-[A-Za-z0-9-]{10,}"
    )),
    ("KEY", re.compile(r"(?i)(?<=bearer )[A-Za-z0-9._~+/-]{16,}=*")),
    ("EMAIL", re.compile(r"(?<![\w.+-])[\w.+-]++@[\w-]+(?:\.[\w-]+)+\b")),
]
# Digits in the usual groups of a card first, then with any spacing.
CARD_START = re.compile(r"\b(?=\d(?:[ -]?\d){12})")
CARDS = (
    re.compile(r"\d{4}([ -]?)\d{4}\1\d{4}\1\d{4}\b"),
    re.compile(r"\d{4}([ -]?)\d{4}\1\d{4}\1\d{4}\1\d{1,3}\b"),
    re.compile(r"\d{4}([ -]?)\d{6}\1\d{4,5}\b"),
    re.compile(r"\d(?:[ -]?\d){12,18}\b"),
)

DOUBLED = {str(d): d * 2 - 9 * (d > 4) for d in range(10)}


def redact(text: str) -> str:
    for name, pattern in PATTERNS:
        text = pattern.sub(f"[{name}]", text)
    return _mask_cards(text)


def _mask_cards(text: str) -> str:
    parts, done = [], 0
    for start in CARD_START.finditer(text):
        if start.start() < done:
            continue
        card = next((m for p in CARDS if (m := p.match(text, start.start())) and _luhn(m[0])), None)
        if card:
            parts += [text[done : card.start()], "[CARD]"]
            done = card.end()
    return "".join([*parts, text[done:]])


def _luhn(text: str) -> bool:
    digits = text.replace(" ", "").replace("-", "")[::-1]
    return (sum(map(int, digits[::2])) + sum(map(DOUBLED.__getitem__, digits[1::2]))) % 10 == 0
