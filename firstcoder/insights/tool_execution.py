"""Trace actual local tool execution attempts from Agent tool events."""

from __future__ import annotations

from collections.abc import Callable
from threading import Lock

from firstcoder.agent.tool_execution import ToolExecutionEvent
from firstcoder.insights.facade import SafeTraceRecorder, current_trace_run
from firstcoder.insights.models import TraceKind, TraceStatus


ToolEventHandler = Callable[[ToolExecutionEvent], None]


class TracingToolExecutionHandler:
    """Pair ``started``/``finished`` events without changing handler semantics."""

    def __init__(self, handler: ToolEventHandler | None = None) -> None:
        self._handler = handler
        self._active_spans: dict[
            tuple[str, str],
            tuple[SafeTraceRecorder, str],
        ] = {}
        self._lock = Lock()

    def __call__(self, event: ToolExecutionEvent) -> None:
        self._record(event)
        if self._handler is not None:
            self._handler(event)

    def _record(self, event: ToolExecutionEvent) -> None:
        active = current_trace_run()
        if active is None:
            return

        key = (active.run_id, event.tool_call.id)
        if event.kind == "started":
            with self._lock:
                if key in self._active_spans:
                    return
                span_id = active.recorder.start_span(
                    active.run_id,
                    kind=TraceKind.TOOL,
                    name=event.tool_call.name,
                    parent_span_id=active.parent_span_id,
                    tool_call_id=event.tool_call.id,
                )
                if span_id is not None:
                    self._active_spans[key] = (active.recorder, span_id)
            return

        if event.kind != "finished":
            return
        with self._lock:
            span = self._active_spans.pop(key, None)
        if span is None:
            return
        recorder, span_id = span
        result = event.result
        status = (
            TraceStatus.SUCCESS
            if result is not None and result.ok
            else TraceStatus.ERROR
        )
        recorder.complete_span(active.run_id, span_id, status=status)


def trace_tool_execution_events(
    handler: ToolEventHandler | None = None,
) -> TracingToolExecutionHandler:
    """Create one tracing handler for one ``AgentLoop``."""

    return TracingToolExecutionHandler(handler)


ToolExecutionEventHandler = TracingToolExecutionHandler
decorate_tool_event_handler = trace_tool_execution_events
