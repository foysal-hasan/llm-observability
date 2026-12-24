"""Quality checks without AI, run on every successful call when it arrives."""

from __future__ import annotations

import json
import re
from collections import Counter
from collections.abc import Iterator
from typing import Literal

REFUSAL = re.compile(
    r"\W*(?:i['’]?m sorry,? but|sorry,? but i (?:can|am)|i (?:can(?:no|['’])t|am unable to|am not able to|won['’]?t) "
    r"(?:help|assist|do|provide|comply|answer|fulfil))",
    re.I,
)
CheckName = Literal["empty_output", "truncated", "refusal", "invalid_json", "repetition", "prompt_leak"]
MIN_REPEATS = 4
REPEATED_LINE = 15  # characters
REPEATED_WORDS = 6
LEAKED_WORDS = 12


def run_checks(system: str, output: str, stop_reason: str = "", expects: str = "text") -> dict[str, str]:
    """Failed checks only, each with an explanation."""
    failed: dict[str, str] = {}
    if stop_reason == "refusal" or REFUSAL.match(output):
        failed["refusal"] = "the model declined to answer"
    elif not output.strip():
        failed["empty_output"] = "the output has no text"
    if stop_reason == "max_tokens":
        failed["truncated"] = "stopped at the token limit"
    if expects == "json" and output.strip() and "refusal" not in failed and (why := _json_error(output)):
        failed["invalid_json"] = why
    words = _words(output)
    if why := _repeats(output, words):
        failed["repetition"] = why
    if _leaks(_words(system), words):
        failed["prompt_leak"] = f"repeats {LEAKED_WORDS} or more words of the system prompt in a row"
    return failed


def _leaks(system: list[str], output: list[str]) -> bool:
    return not set(_runs(system, LEAKED_WORDS)).isdisjoint(_runs(output, LEAKED_WORDS))


def _json_error(output: str) -> str:
    try:
        json.loads(output, parse_int=str)  # Python refuses to convert very long numbers, which are valid JSON.
    except json.JSONDecodeError as e:
        return f"{e.msg} at character {e.pos}"
    except RecursionError:
        return "nested too deeply to read"
    return ""


def _words(text: str) -> list[str]:
    return re.findall(r"\w+", text.lower())


def _runs(words: list[str], size: int) -> Iterator[tuple[str, ...]]:
    return zip(*(words[i:] for i in range(size)), strict=False)


def _repeats(output: str, words: list[str]) -> str:
    lines = Counter(line for raw in output.splitlines() if len(line := raw.strip()) > REPEATED_LINE)
    for _, times in lines.most_common(1):
        if times >= MIN_REPEATS:
            return f"a line appears {times} times"
    for run, times in Counter(_runs(words, REPEATED_WORDS)).most_common(1):
        if times >= MIN_REPEATS:
            return f"'{' '.join(run)[:200]}' appears {times} times"
    return ""
