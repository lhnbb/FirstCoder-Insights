from __future__ import annotations

import json
from pathlib import Path
from threading import Thread

import pytest

from firstcoder.agent.tool_execution import ToolExecutionEvent
from firstcoder.context.events import SessionEvent
from firstcoder.context.store import JsonlSessionStore
from firstcoder.insights.facade import SafeTraceRecorder, bind_trace_run
from firstcoder.insights.reader import TraceReader
from firstcoder.insights.recorder import TraceRecorder
from firstcoder.insights.tool_execution import TracingToolExecutionHandler
from firstcoder.providers.types import ToolCall
from firstcoder.tools.types import ToolResult


class FailingStore(JsonlSessionStore):
    def __init__(self, root: Path, event_type: str) -> None:
        super().__init__(root)
        self.event_type = event_type
        self.failure_count = 0

    def append_event(
        self,
        event: SessionEvent,
        *,
        maintain_index: bool = True,
    ) -> None:
        if event.type == self.event_type:
            self.failure_count += 1
            raise OSError(f"fail {event.type}")
        super().append_event(event, maintain_index=maintain_index)


def test_disabled_and_no_active_run_are_zero_event_passthrough(tmp_path: Path) -> None:
    store = JsonlSessionStore(tmp_path)
    safe = SafeTraceRecorder(TraceRecorder(store=store, session_id="sess"), enabled=False)
    received: list[ToolExecutionEvent] = []
    handler = TracingToolExecutionHandler(received.append)
    event = _event("started", "call_1")

    handler(event)
    with bind_trace_run(safe, "run_disabled"):
        handler(event)

    assert received == [event, event]
    assert received[0] is event
    assert store.list_events("sess") == []


def test_success_error_and_parallel_calls_have_independent_spans(tmp_path: Path) -> None:
    store, safe = _active_recorder(tmp_path, "run_tools")
    handler = TracingToolExecutionHandler()
    first = ToolCall("call_1", "grep", {"secret_argument": "one"})
    second = ToolCall("call_2", "view", {"secret_argument": "two"})

    def emit(call: ToolCall, ok: bool) -> None:
        with bind_trace_run(safe, "run_tools"):
            handler(ToolExecutionEvent("started", call))
            handler(
                ToolExecutionEvent(
                    "finished",
                    call,
                    result=ToolResult(
                        call.name,
                        ok,
                        "SECRET_RESULT_CONTENT",
                        {"private": "SECRET_RESULT_DATA"},
                        "SECRET_RESULT_ERROR" if not ok else None,
                    ),
                )
            )

    threads = [Thread(target=emit, args=(first, True)), Thread(target=emit, args=(second, False))]
    for thread in threads:
        thread.start()
    for thread in threads:
        thread.join()

    spans = TraceReader(store=store).get_run("sess", "run_tools").spans  # type: ignore[union-attr]
    by_call = {span.tool_call_id: span for span in spans}
    assert {(span.name, span.status) for span in spans} == {
        ("grep", "success"),
        ("view", "error"),
    }
    assert set(by_call) == {"call_1", "call_2"}
    serialized = json.dumps([event.to_dict() for event in store.list_events("sess")])
    for secret in (
        "secret_argument",
        "SECRET_RESULT_CONTENT",
        "SECRET_RESULT_DATA",
        "SECRET_RESULT_ERROR",
    ):
        assert secret not in serialized


def test_non_execution_duplicate_and_orphan_events_do_not_create_fake_spans(
    tmp_path: Path,
) -> None:
    store, safe = _active_recorder(tmp_path, "run_edges")
    handler = TracingToolExecutionHandler()
    call = ToolCall("call_1", "write", {"content": "secret"})
    other = ToolCall("call_orphan", "view", {})

    with bind_trace_run(safe, "run_edges"):
        for kind in ("permission_requested", "denied", "skipped", "interrupted"):
            handler(ToolExecutionEvent(kind, call))  # type: ignore[arg-type]
        handler(ToolExecutionEvent("finished", other, result=ToolResult("view", True, "ok")))
        handler(ToolExecutionEvent("started", call))
        handler(ToolExecutionEvent("started", call))
        handler(ToolExecutionEvent("finished", call, result=ToolResult("write", True, "ok")))
        handler(ToolExecutionEvent("finished", call, result=ToolResult("write", True, "ok")))

    spans = TraceReader(store=store).get_run("sess", "run_edges").spans  # type: ignore[union-attr]
    assert [(span.tool_call_id, span.status) for span in spans] == [("call_1", "success")]


@pytest.mark.parametrize("event_type", ["trace_span_started", "trace_span_completed"])
def test_trace_failures_are_fail_open_and_downstream_is_unchanged(
    tmp_path: Path,
    event_type: str,
) -> None:
    store = FailingStore(tmp_path, event_type)
    strict = TraceRecorder(store=store, session_id="sess")
    strict.start_run(run_id="run_failure")
    safe = SafeTraceRecorder(strict)
    received: list[ToolExecutionEvent] = []
    handler = TracingToolExecutionHandler(received.append)
    started = _event("started", "call_1")
    finished = _event("finished", "call_1", ok=True)

    with bind_trace_run(safe, "run_failure"):
        handler(started)
        handler(finished)

    assert received == [started, finished]
    assert store.failure_count == 1
    assert safe.disabled


def test_downstream_exception_propagates_by_identity_and_leaves_span_incomplete(
    tmp_path: Path,
) -> None:
    store, safe = _active_recorder(tmp_path, "run_handler_error")
    error = RuntimeError("downstream failure")
    calls: list[ToolExecutionEvent] = []

    def downstream(event: ToolExecutionEvent) -> None:
        calls.append(event)
        raise error

    handler = TracingToolExecutionHandler(downstream)
    event = _event("started", "call_1")
    with bind_trace_run(safe, "run_handler_error"):
        with pytest.raises(RuntimeError) as exc_info:
            handler(event)

    assert exc_info.value is error
    assert calls == [event]
    span = TraceReader(store=store).get_run("sess", "run_handler_error").spans[0]  # type: ignore[union-attr]
    assert span.tool_call_id == "call_1"
    assert not span.is_complete


def _active_recorder(
    root: Path,
    run_id: str,
) -> tuple[JsonlSessionStore, SafeTraceRecorder]:
    store = JsonlSessionStore(root)
    strict = TraceRecorder(store=store, session_id="sess")
    strict.start_run(run_id=run_id)
    return store, SafeTraceRecorder(strict)


def _event(
    kind: str,
    call_id: str,
    *,
    ok: bool | None = None,
) -> ToolExecutionEvent:
    result = None if ok is None else ToolResult("grep", ok, "private")
    return ToolExecutionEvent(  # type: ignore[arg-type]
        kind,
        ToolCall(call_id, "grep", {"private": "argument"}),
        result=result,
    )
