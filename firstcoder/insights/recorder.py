"""Append trace facts to the existing session JSONL store."""

from __future__ import annotations

import time
import uuid
from collections.abc import Callable, Mapping
from dataclasses import dataclass
from enum import Enum
from threading import Lock
from typing import Any

from firstcoder.context.events import SessionEvent
from firstcoder.context.identity import new_event_id
from firstcoder.context.models import utc_now_iso
from firstcoder.context.store import JsonlSessionStore
from firstcoder.insights.models import TRACE_SCHEMA_VERSION, TraceKind


_SENSITIVE_ATTRIBUTE_FRAGMENTS = frozenset(
    {
        "argument",
        "body",
        "completion",
        "content",
        "input_text",
        "output_text",
        "prompt",
        "request",
        "response",
        "result",
    }
)


@dataclass(slots=True)
class _ActiveTrace:
    started_monotonic: float
    kind: str
    name: str
    parent_span_id: str | None = None
    message_id: str | None = None
    tool_call_id: str | None = None


class TraceRecorder:
    """Record trace metadata without copying model or tool content.

    ``monotonic`` and ``wall_clock`` are injectable to make timing behavior
    deterministic in tests. Durations are only derived from ``monotonic``.
    """

    def __init__(
        self,
        *,
        store: JsonlSessionStore,
        session_id: str,
        monotonic: Callable[[], float] = time.monotonic,
        wall_clock: Callable[[], str] = utc_now_iso,
    ) -> None:
        self.store = store
        self.session_id = session_id
        self._monotonic = monotonic
        self._wall_clock = wall_clock
        self._runs: dict[str, _ActiveTrace] = {}
        self._spans: dict[tuple[str, str], _ActiveTrace] = {}
        self._lock = Lock()

    def start_run(
        self,
        *,
        name: str = "agent_run",
        run_id: str | None = None,
        attributes: Mapping[str, Any] | None = None,
        metrics: Mapping[str, Any] | None = None,
    ) -> str:
        run_id = run_id or _new_trace_id("run")
        with self._lock:
            if run_id in self._runs:
                raise ValueError(f"run is already active: {run_id}")
            active = _ActiveTrace(
                started_monotonic=self._monotonic(),
                kind=TraceKind.RUN.value,
                name=name,
            )
            self._append(
                "trace_run_started",
                {
                    **self._base_payload(
                        run_id=run_id,
                        kind=active.kind,
                        name=name,
                        attributes=attributes,
                        metrics=metrics,
                    ),
                    "started_at": self._wall_clock(),
                    "ended_at": None,
                    "duration_ms": None,
                    "status": None,
                },
            )
            self._runs[run_id] = active
        return run_id

    def complete_run(
        self,
        run_id: str,
        *,
        status: str | Enum,
        stop_reason: str | None = None,
        attributes: Mapping[str, Any] | None = None,
        metrics: Mapping[str, Any] | None = None,
    ) -> None:
        with self._lock:
            active = self._runs.get(run_id)
            if active is None:
                raise KeyError(f"run is not active: {run_id}")
            payload = self._base_payload(
                run_id=run_id,
                kind=active.kind,
                name=active.name,
                attributes=attributes,
                metrics=metrics,
            )
            payload.update(
                {
                    "started_at": None,
                    "ended_at": self._wall_clock(),
                    "duration_ms": _duration_ms(active.started_monotonic, self._monotonic()),
                    "status": _string_value(status),
                    "stop_reason": stop_reason,
                }
            )
            self._append("trace_run_completed", payload)
            del self._runs[run_id]

    def start_span(
        self,
        run_id: str,
        *,
        kind: str | Enum,
        name: str,
        span_id: str | None = None,
        parent_span_id: str | None = None,
        message_id: str | None = None,
        tool_call_id: str | None = None,
        attributes: Mapping[str, Any] | None = None,
        metrics: Mapping[str, Any] | None = None,
    ) -> str:
        span_id = span_id or _new_trace_id("span")
        with self._lock:
            key = (run_id, span_id)
            if key in self._spans:
                raise ValueError(f"span is already active: {run_id}/{span_id}")
            active = _ActiveTrace(
                started_monotonic=self._monotonic(),
                kind=_string_value(kind),
                name=name,
                parent_span_id=parent_span_id,
                message_id=message_id,
                tool_call_id=tool_call_id,
            )
            payload = self._base_payload(
                run_id=run_id,
                span_id=span_id,
                kind=active.kind,
                name=name,
                parent_span_id=parent_span_id,
                message_id=message_id,
                tool_call_id=tool_call_id,
                attributes=attributes,
                metrics=metrics,
            )
            payload.update(
                {
                    "started_at": self._wall_clock(),
                    "ended_at": None,
                    "duration_ms": None,
                    "status": None,
                }
            )
            self._append("trace_span_started", payload)
            self._spans[(run_id, span_id)] = active
        return span_id

    def complete_span(
        self,
        run_id: str,
        span_id: str,
        *,
        status: str | Enum,
        attributes: Mapping[str, Any] | None = None,
        metrics: Mapping[str, Any] | None = None,
    ) -> None:
        with self._lock:
            key = (run_id, span_id)
            active = self._spans.get(key)
            if active is None:
                raise KeyError(f"span is not active: {run_id}/{span_id}")
            payload = self._base_payload(
                run_id=run_id,
                span_id=span_id,
                kind=active.kind,
                name=active.name,
                parent_span_id=active.parent_span_id,
                message_id=active.message_id,
                tool_call_id=active.tool_call_id,
                attributes=attributes,
                metrics=metrics,
            )
            payload.update(
                {
                    "started_at": None,
                    "ended_at": self._wall_clock(),
                    "duration_ms": _duration_ms(active.started_monotonic, self._monotonic()),
                    "status": _string_value(status),
                }
            )
            self._append("trace_span_completed", payload)
            del self._spans[key]

    def _base_payload(
        self,
        *,
        run_id: str,
        kind: str,
        name: str,
        span_id: str | None = None,
        parent_span_id: str | None = None,
        message_id: str | None = None,
        tool_call_id: str | None = None,
        attributes: Mapping[str, Any] | None = None,
        metrics: Mapping[str, Any] | None = None,
    ) -> dict[str, Any]:
        payload: dict[str, Any] = {
            "schema_version": TRACE_SCHEMA_VERSION,
            "session_id": self.session_id,
            "run_id": run_id,
            "kind": kind,
            "name": name,
            "attributes": _safe_attributes(attributes),
            "metrics": _safe_metrics(metrics),
        }
        if span_id is not None:
            payload.update(
                {
                    "span_id": span_id,
                    "parent_span_id": parent_span_id,
                    "message_id": message_id,
                    "tool_call_id": tool_call_id,
                }
            )
        return payload

    def _append(self, event_type: str, payload: dict[str, Any]) -> None:
        created_at = str(payload.get("started_at") or payload.get("ended_at") or self._wall_clock())
        self.store.append_event(
            SessionEvent(
                id=new_event_id(),
                session_id=self.session_id,
                type=event_type,
                payload=payload,
                created_at=created_at,
            ),
            maintain_index=False,
        )


def _safe_attributes(attributes: Mapping[str, Any] | None) -> dict[str, Any]:
    if not attributes:
        return {}
    return {
        str(key): value
        for key, value in attributes.items()
        if not any(fragment in str(key).lower() for fragment in _SENSITIVE_ATTRIBUTE_FRAGMENTS)
        and isinstance(value, str | int | float | bool | type(None))
    }


def _safe_metrics(metrics: Mapping[str, Any] | None) -> dict[str, int | float | None]:
    if not metrics:
        return {}
    return {
        str(key): value
        for key, value in metrics.items()
        if not isinstance(value, bool) and isinstance(value, int | float | type(None))
    }


def _duration_ms(start: float, end: float) -> float:
    return round(max(0.0, end - start) * 1000.0, 3)


def _string_value(value: str | Enum) -> str:
    return str(value.value) if isinstance(value, Enum) else str(value)


def _new_trace_id(prefix: str) -> str:
    return f"{prefix}_{uuid.uuid4().hex[:12]}"


Recorder = TraceRecorder
