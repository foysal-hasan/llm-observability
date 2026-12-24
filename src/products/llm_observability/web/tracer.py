"""Sends your model calls to LLM observability. Standard library only; copy this file into your app.

    tracer = Tracer("https://app.example.com", api_key="...")
    with tracer.trace(feature="support-chat", model="claude-opus-5-6", system=system, input=question) as t:
        t.from_response(client.messages.create(...))

It sends in the background. If the service cannot be reached, it drops traces and logs a warning, and
your app goes on.
"""

from __future__ import annotations

import atexit
import json
import logging
import queue
import threading
import time
import urllib.error
import urllib.request
import uuid
from collections.abc import Callable, Iterator
from contextlib import contextmanager
from datetime import UTC, datetime
from typing import Any

log = logging.getLogger("llm_observability")
PATH = "/api/v1/llm-observability/traces"
MAX_TEXT, MAX_ERROR = 400_000, 10_000  # characters the service accepts
BATCH_TRACES, BATCH_BYTES = 50, 4_000_000
WAITS = (0.2, 1.0, 5.0)


class Trace:
    def __init__(self, **fields: Any):
        self.fields: dict[str, Any] = {"id": uuid.uuid4().hex, "ts": datetime.now(UTC).isoformat(), **fields}

    def set(self, **fields: Any) -> None:
        self.fields.update(fields)

    def from_response(self, response: Any) -> None:
        """Read text, usage and stop reason from a Claude Messages API response."""
        usage = response.usage
        self.set(
            output="".join(b.text for b in response.content if b.type == "text"),
            stop_reason=response.stop_reason or "", input_tokens=usage.input_tokens, output_tokens=usage.output_tokens,
            cache_read_input_tokens=getattr(usage, "cache_read_input_tokens", 0) or 0,
            cache_creation_input_tokens=getattr(usage, "cache_creation_input_tokens", 0) or 0,
        )


class Tracer:
    def __init__(
        self, url: str, api_key: str, send: Callable[[bytes], None] | None = None, max_queue: int = 10_000
    ):
        self._url, self._api_key = url.rstrip("/") + PATH, api_key
        self._send = send or self._post
        self._queue: queue.Queue[bytes] = queue.Queue(max_queue)
        self.dropped = 0
        threading.Thread(target=self._work, daemon=True).start()
        atexit.register(self.flush)

    @contextmanager
    def trace(self, **fields: Any) -> Iterator[Trace]:
        trace, started = Trace(**fields), time.perf_counter()
        try:
            yield trace
        except BaseException as e:
            trace.set(status="error", error=f"{type(e).__name__}: {e}"[:MAX_ERROR])
            raise
        finally:
            trace.set(latency_ms=(time.perf_counter() - started) * 1000)
            self._add(trace.fields)

    def _add(self, fields: dict[str, Any]) -> None:
        for name in ("system", "input", "output"):
            if isinstance(fields.get(name), str):
                fields[name] = fields[name][:MAX_TEXT]
        try:
            self._queue.put_nowait(json.dumps(fields).encode())
        except (queue.Full, TypeError, ValueError) as e:
            self._drop(1, e)

    def flush(self, timeout: float = 10) -> bool:
        """Wait until everything is sent or dropped."""
        end = time.monotonic() + timeout
        while self._queue.unfinished_tasks and time.monotonic() < end:
            time.sleep(0.02)
        return not self._queue.unfinished_tasks

    def _work(self) -> None:
        waiting: bytes | None = None
        while True:
            batch = [waiting or self._queue.get()]
            waiting, size = None, len(batch[0])
            while len(batch) < BATCH_TRACES:
                try:
                    waiting = self._queue.get_nowait()
                except queue.Empty:
                    break
                if size + len(waiting) > BATCH_BYTES:
                    break  # It starts the next batch.
                batch.append(waiting)
                size, waiting = size + len(waiting), None
            self._deliver(batch)
            for _ in batch:
                self._queue.task_done()

    def _deliver(self, batch: list[bytes]) -> None:
        body = b'{"traces": [' + b",".join(batch) + b"]}"
        for wait in (*WAITS, None):
            try:
                self._send(body)
                return
            except urllib.error.HTTPError as e:
                if e.code == 422 and len(batch) > 1:  # One bad trace must not take the others with it.
                    self._deliver(batch[: len(batch) // 2])
                    self._deliver(batch[len(batch) // 2 :])
                    return
                if wait is None or (e.code < 500 and e.code != 429):
                    self._drop(len(batch), e)
                    return
                time.sleep(max(wait, _retry_after(e)))
            except Exception as e:  # A problem with logging must never break the app.
                if wait is None:
                    self._drop(len(batch), e)
                    return
                time.sleep(wait)

    def _drop(self, count: int, reason: Exception) -> None:
        self.dropped += count
        log.warning("Dropped %d traces: %s", count, reason)

    def _post(self, body: bytes) -> None:
        headers = {"Content-Type": "application/json", "Authorization": f"Bearer {self._api_key}"}
        request = urllib.request.Request(self._url, body, headers)  # noqa: S310
        urllib.request.urlopen(request, timeout=10).close()  # noqa: S310


def _retry_after(error: urllib.error.HTTPError) -> float:
    """How long a service that is too busy asks to wait, but never more than a minute."""
    value = (error.headers.get("Retry-After") if error.headers else "") or ""
    return min(60.0, float(value)) if value.isdigit() else 0.0
