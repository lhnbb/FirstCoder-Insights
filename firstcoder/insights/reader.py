"""Replay trace facts from session JSONL without affecting SessionView."""

from __future__ import annotations

from typing import Any

from firstcoder.context.events import SessionEvent
from firstcoder.context.store import JsonlSessionStore
from firstcoder.insights.models import TraceKind, TraceRun, TraceSpan


_KNOWN_TRACE_EVENTS = {
    "trace_run_started",
    "trace_run_completed",
    "trace_span_started",
    "trace_span_completed",
}


class TraceReader:
    def __init__(self, *, store: JsonlSessionStore) -> None:
        self.store = store

    def list_runs(self, session_id: str) -> list[TraceRun]:
        runs: dict[str, TraceRun] = {}
        span_indexes: dict[str, dict[str, TraceSpan]] = {}

        for event in self.store.list_events(session_id):
            if event.type not in _KNOWN_TRACE_EVENTS:
                continue
            payload = event.payload
            run_id = _identifier(payload.get("run_id"))
            if run_id is None:
                continue

            run = runs.get(run_id)
            if run is None:
                run = TraceRun(
                    run_id=run_id,
                    name=str(payload.get("name") or ""),
                    session_id=session_id,
                    kind=str(payload.get("kind") or TraceKind.RUN.value),
                    schema_version=_schema_version(payload.get("schema_version")),
                )
                runs[run_id] = run
                span_indexes[run_id] = {}

            if event.type == "trace_run_started":
                _apply_run_started(run, payload, event)
            elif event.type == "trace_run_completed":
                _apply_run_completed(run, payload, event)
            else:
                self._apply_span_event(
                    run,
                    span_indexes[run_id],
                    event=event,
                    payload=payload,
                )

        return list(runs.values())

    def get_run(self, session_id: str, run_id: str) -> TraceRun | None:
        return next(
            (run for run in self.list_runs(session_id) if run.run_id == run_id),
            None,
        )

    def read_run(self, session_id: str, run_id: str) -> TraceRun | None:
        """Alias kept for callers that phrase the operation as a read."""

        return self.get_run(session_id, run_id)

    @staticmethod
    def _apply_span_event(
        run: TraceRun,
        span_index: dict[str, TraceSpan],
        *,
        event: SessionEvent,
        payload: dict[str, Any],
    ) -> None:
        span_id = _identifier(payload.get("span_id"))
        if span_id is None:
            return
        span = span_index.get(span_id)
        if span is None:
            span = TraceSpan.from_dict(payload)
            span.session_id = run.session_id
            span.run_id = run.run_id
            span.span_id = span_id
            span_index[span_id] = span
            run.spans.append(span)

        if event.type == "trace_span_started":
            _apply_span_started(span, payload, event)
        elif event.type == "trace_span_completed":
            _apply_span_completed(span, payload, event)


def _apply_run_started(run: TraceRun, payload: dict[str, Any], event: SessionEvent) -> None:
    run.schema_version = _schema_version(payload.get("schema_version"))
    run.kind = str(payload.get("kind") or run.kind)
    run.name = str(payload.get("name") or run.name)
    run.started_at = _optional_string(payload.get("started_at")) or event.created_at
    run.attributes.update(_mapping(payload.get("attributes")))
    run.metrics.update(_mapping(payload.get("metrics")))


def _apply_run_completed(run: TraceRun, payload: dict[str, Any], event: SessionEvent) -> None:
    run.schema_version = _schema_version(payload.get("schema_version"))
    run.kind = str(payload.get("kind") or run.kind)
    run.name = str(payload.get("name") or run.name)
    run.ended_at = _optional_string(payload.get("ended_at")) or event.created_at
    run.duration_ms = _optional_number(payload.get("duration_ms"))
    run.status = _optional_string(payload.get("status"))
    run.stop_reason = _optional_string(payload.get("stop_reason"))
    run.attributes.update(_mapping(payload.get("attributes")))
    run.metrics.update(_mapping(payload.get("metrics")))


def _apply_span_started(span: TraceSpan, payload: dict[str, Any], event: SessionEvent) -> None:
    _apply_span_identity(span, payload)
    span.started_at = _optional_string(payload.get("started_at")) or event.created_at
    span.attributes.update(_mapping(payload.get("attributes")))
    span.metrics.update(_mapping(payload.get("metrics")))


def _apply_span_completed(span: TraceSpan, payload: dict[str, Any], event: SessionEvent) -> None:
    _apply_span_identity(span, payload)
    span.ended_at = _optional_string(payload.get("ended_at")) or event.created_at
    span.duration_ms = _optional_number(payload.get("duration_ms"))
    span.status = _optional_string(payload.get("status"))
    span.attributes.update(_mapping(payload.get("attributes")))
    span.metrics.update(_mapping(payload.get("metrics")))


def _apply_span_identity(span: TraceSpan, payload: dict[str, Any]) -> None:
    span.schema_version = _schema_version(payload.get("schema_version"))
    span.kind = str(payload.get("kind") or span.kind)
    span.name = str(payload.get("name") or span.name)
    span.parent_span_id = _prefer(payload, "parent_span_id", span.parent_span_id)
    span.message_id = _prefer(payload, "message_id", span.message_id)
    span.tool_call_id = _prefer(payload, "tool_call_id", span.tool_call_id)


def _prefer(payload: dict[str, Any], key: str, current: str | None) -> str | None:
    return _optional_string(payload[key]) if key in payload else current


def _mapping(value: Any) -> dict[str, Any]:
    return dict(value) if isinstance(value, dict) else {}


def _identifier(value: Any) -> str | None:
    if value is None:
        return None
    result = str(value)
    return result or None


def _optional_string(value: Any) -> str | None:
    return None if value is None else str(value)


def _optional_number(value: Any) -> float | None:
    if value is None or isinstance(value, bool):
        return None
    try:
        return float(value)
    except (TypeError, ValueError):
        return None


def _schema_version(value: Any) -> int:
    try:
        return int(value)
    except (TypeError, ValueError):
        return 1


Reader = TraceReader
