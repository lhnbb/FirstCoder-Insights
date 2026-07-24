from __future__ import annotations

import json
import os
from pathlib import Path

import pytest

from firstcoder.context.events import SessionEvent
from firstcoder.context.store import JsonlSessionStore
from firstcoder.insights.models import TraceKind, TraceRun, TraceSpan, TraceStatus
from firstcoder.insights.reader import TraceReader
from firstcoder.insights.recorder import TraceRecorder


class SequenceClock:
    def __init__(self, *values: float | str) -> None:
        self.values = iter(values)

    def __call__(self) -> float | str:
        return next(self.values)


class FailingStore(JsonlSessionStore):
    def __init__(self, root: Path) -> None:
        super().__init__(root)
        self.fail_next: str | None = None

    def append_event(
        self,
        event: SessionEvent,
        *,
        maintain_index: bool = True,
    ) -> None:
        if event.type == self.fail_next:
            self.fail_next = None
            raise OSError(f"controlled failure: {event.type}")
        super().append_event(event, maintain_index=maintain_index)


def test_models_round_trip_and_ignore_unknown_fields() -> None:
    span = TraceSpan.from_dict(
        {
            "schema_version": 0,
            "run_id": "run_1",
            "span_id": "span_1",
            "kind": "future_kind",
            "name": "call",
            "metrics": {"input_tokens": None},
            "future_field": {"anything": True},
        }
    )
    run = TraceRun.from_dict(
        {
            "schema_version": 0,
            "run_id": "run_1",
            "name": "task",
            "spans": [span.to_dict()],
            "future_field": "ignored",
        }
    )

    assert TraceRun.from_dict(run.to_dict()).to_dict() == run.to_dict()
    assert run.spans[0].metrics["input_tokens"] is None
    assert run.spans[0].kind == "future_kind"
    assert TraceStatus.WAITING.value == "waiting"


def test_recorder_appends_four_events_and_uses_monotonic_duration(tmp_path: Path) -> None:
    store = JsonlSessionStore(tmp_path)
    recorder = TraceRecorder(
        store=store,
        session_id="sess_1",
        monotonic=SequenceClock(100.0, 200.0, 200.25, 100.5),  # type: ignore[arg-type]
        wall_clock=SequenceClock(
            "2026-01-01T01:00:00Z",
            "2026-01-01T00:00:00Z",
            "2025-12-31T23:00:00Z",
            "2025-12-31T22:00:00Z",
        ),  # type: ignore[arg-type]
    )

    run_id = recorder.start_run(
        run_id="run_1",
        attributes={"environment": "test", "model": "demo", "prompt": "secret"},
        metrics={"input_tokens": None, "response": "secret"},
    )
    span_id = recorder.start_span(
        run_id,
        span_id="span_1",
        kind=TraceKind.TOOL,
        name="read",
        tool_call_id="call_1",
        attributes={"tool_name": "read", "arguments": {"path": "secret"}},
    )
    recorder.complete_span(run_id, span_id, status=TraceStatus.SUCCESS)
    recorder.complete_run(run_id, status=TraceStatus.ERROR, stop_reason="tool_error")

    events = store.list_events("sess_1")
    assert [event.type for event in events] == [
        "trace_run_started",
        "trace_span_started",
        "trace_span_completed",
        "trace_run_completed",
    ]
    assert events[2].payload["duration_ms"] == 250.0
    assert events[3].payload["duration_ms"] == 500.0
    assert events[0].payload["attributes"]["environment"] == "test"
    assert events[0].payload["metrics"] == {"input_tokens": None}
    serialized = json.dumps([event.to_dict() for event in events])
    assert "secret" not in serialized
    assert "prompt" not in serialized
    assert "arguments" not in serialized


def test_trace_append_preserves_view_and_index_but_message_updates_index(
    tmp_path: Path,
) -> None:
    store = JsonlSessionStore(tmp_path)
    store.append_event(
        _event(
            "created",
            "session_created",
            {"title": "Indexed session"},
        )
    )
    before_view = store.rebuild_session_view("sess_1")
    index_path = tmp_path / "session_index.json"
    before_index = index_path.read_bytes()
    fixed_mtime_ns = 1_600_000_000_000_000_000
    os.utime(index_path, ns=(fixed_mtime_ns, fixed_mtime_ns))

    recorder = TraceRecorder(store=store, session_id="sess_1")
    run_id = recorder.start_run(run_id="run_index_independent")
    recorder.complete_run(run_id, status=TraceStatus.SUCCESS)

    assert [run.run_id for run in TraceReader(store=store).list_runs("sess_1")] == [
        "run_index_independent"
    ]
    assert store.rebuild_session_view("sess_1") == before_view
    assert index_path.read_bytes() == before_index
    assert index_path.stat().st_mtime_ns == fixed_mtime_ns

    store.append_event(
        _event(
            "message",
            "user_message",
            {
                "message_id": "msg_1",
                "parts": [{"id": "part_1", "kind": "text", "content": "hello"}],
            },
        )
    )

    index = json.loads(index_path.read_text(encoding="utf-8"))
    record = index["sessions"]["sess_1"]
    assert index_path.stat().st_mtime_ns != fixed_mtime_ns
    assert record["message_count"] == 1
    assert record["latest_user_input"] == "hello"


def test_reader_rebuilds_completed_and_incomplete_runs_and_spans(tmp_path: Path) -> None:
    store = JsonlSessionStore(tmp_path)
    for event in [
        _event("1", "trace_run_started", {"run_id": "run_1", "name": "one", "started_at": "t1"}),
        _event(
            "2",
            "trace_span_started",
            {
                "run_id": "run_1",
                "span_id": "span_done",
                "kind": "provider",
                "name": "complete",
                "started_at": "t2",
            },
        ),
        _event(
            "3",
            "trace_span_completed",
            {
                "run_id": "run_1",
                "span_id": "span_done",
                "kind": "provider",
                "name": "complete",
                "ended_at": "t3",
                "duration_ms": 12,
                "status": "error",
                "unknown": True,
            },
        ),
        _event(
            "4",
            "trace_span_started",
            {
                "run_id": "run_1",
                "span_id": "span_open",
                "kind": "tool",
                "name": "read",
                "started_at": "t4",
            },
        ),
        _event(
            "5",
            "trace_run_completed",
            {
                "run_id": "run_1",
                "kind": "run",
                "name": "one",
                "ended_at": "t5",
                "duration_ms": 50,
                "status": "error",
                "stop_reason": "provider_error",
            },
        ),
        _event("6", "trace_run_started", {"run_id": "run_2", "name": "two", "started_at": "t6"}),
        _event("7", "trace_future_event", {"run_id": "run_2", "future": "ignored"}),
        _event("8", "trace_run_started", {"run_id": "run_3", "name": "three", "started_at": "t8"}),
        _event(
            "9",
            "trace_run_completed",
            {
                "run_id": "run_3",
                "name": "three",
                "ended_at": "t9",
                "duration_ms": 10,
                "status": "success",
            },
        ),
    ]:
        store.append_event(event)

    reader = TraceReader(store=store)
    runs = reader.list_runs("sess_1")

    assert [run.run_id for run in runs] == ["run_1", "run_2", "run_3"]
    assert runs[0].is_complete
    assert runs[0].status == "error"
    assert runs[0].spans[0].status == "error"
    assert runs[0].spans[0].is_complete
    assert not runs[0].spans[1].is_complete
    assert runs[1].started_at == "t6"
    assert not runs[1].is_complete
    assert runs[2].status == "success"
    assert runs[2].is_complete
    assert reader.get_run("sess_1", "run_2") is not None
    assert reader.get_run("sess_1", "missing") is None


def test_reader_ignores_legacy_session_events_and_projection_is_unchanged(tmp_path: Path) -> None:
    store = JsonlSessionStore(tmp_path)
    store.append_event(_event("legacy", "session_created", {"title": "old"}))
    store.append_event(_event("unknown", "trace_future_event", {"run_id": "future"}))
    store.append_event(
        _event(
            "trace",
            "trace_run_started",
            {
                "schema_version": 0,
                "run_id": "old_run",
                "name": "old",
                "started_at": "old-time",
                "new_field": "ignored",
            },
        )
    )

    assert [run.run_id for run in TraceReader(store=store).list_runs("sess_1")] == ["old_run"]
    view = store.rebuild_session_view("sess_1")
    assert view.messages == []
    assert view.metadata["title"] == "old"


def test_start_append_failure_leaves_no_active_run_or_span(tmp_path: Path) -> None:
    store = FailingStore(tmp_path)
    recorder = TraceRecorder(store=store, session_id="sess_1")

    store.fail_next = "trace_run_started"
    with pytest.raises(OSError, match="controlled failure"):
        recorder.start_run(run_id="run_retry")
    assert recorder.start_run(run_id="run_retry") == "run_retry"

    store.fail_next = "trace_span_started"
    with pytest.raises(OSError, match="controlled failure"):
        recorder.start_span(
            "run_retry",
            span_id="span_retry",
            kind=TraceKind.TOOL,
            name="read",
        )
    assert (
        recorder.start_span(
            "run_retry",
            span_id="span_retry",
            kind=TraceKind.TOOL,
            name="read",
        )
        == "span_retry"
    )

    assert [event.type for event in store.list_events("sess_1")] == [
        "trace_run_started",
        "trace_span_started",
    ]


def test_complete_append_failure_retains_active_state_for_retry(tmp_path: Path) -> None:
    store = FailingStore(tmp_path)
    recorder = TraceRecorder(store=store, session_id="sess_1")
    recorder.start_run(run_id="run_retry")
    recorder.start_span(
        "run_retry",
        span_id="span_retry",
        kind=TraceKind.PROVIDER,
        name="complete",
    )

    store.fail_next = "trace_span_completed"
    with pytest.raises(OSError, match="controlled failure"):
        recorder.complete_span("run_retry", "span_retry", status=TraceStatus.WAITING)
    recorder.complete_span("run_retry", "span_retry", status=TraceStatus.WAITING)

    store.fail_next = "trace_run_completed"
    with pytest.raises(OSError, match="controlled failure"):
        recorder.complete_run("run_retry", status=TraceStatus.WAITING)
    recorder.complete_run("run_retry", status=TraceStatus.WAITING)

    events = store.list_events("sess_1")
    assert [event.type for event in events] == [
        "trace_run_started",
        "trace_span_started",
        "trace_span_completed",
        "trace_run_completed",
    ]
    assert events[2].payload["status"] == "waiting"
    assert events[3].payload["status"] == "waiting"
    with pytest.raises(KeyError, match="span is not active"):
        recorder.complete_span("run_retry", "span_retry", status=TraceStatus.SUCCESS)
    with pytest.raises(KeyError, match="run is not active"):
        recorder.complete_run("run_retry", status=TraceStatus.SUCCESS)


def test_duplicate_active_ids_are_rejected_without_resetting_timing(tmp_path: Path) -> None:
    store = JsonlSessionStore(tmp_path)
    recorder = TraceRecorder(
        store=store,
        session_id="sess_1",
        monotonic=SequenceClock(1.0, 2.0, 2.25, 1.5),  # type: ignore[arg-type]
    )
    recorder.start_run(run_id="run_duplicate")
    recorder.start_span(
        "run_duplicate",
        span_id="span_duplicate",
        kind=TraceKind.TOOL,
        name="original",
    )

    with pytest.raises(ValueError, match="run is already active"):
        recorder.start_run(run_id="run_duplicate", name="replacement")
    with pytest.raises(ValueError, match="span is already active"):
        recorder.start_span(
            "run_duplicate",
            span_id="span_duplicate",
            kind=TraceKind.TOOL,
            name="replacement",
        )

    recorder.complete_span("run_duplicate", "span_duplicate", status=TraceStatus.SUCCESS)
    recorder.complete_run("run_duplicate", status=TraceStatus.SUCCESS)
    events = store.list_events("sess_1")

    assert events[1].payload["name"] == "original"
    assert events[2].payload["duration_ms"] == 250.0
    assert events[3].payload["duration_ms"] == 500.0


def _event(event_id: str, event_type: str, payload: dict[str, object]) -> SessionEvent:
    return SessionEvent(
        id=f"evt_{event_id}",
        session_id="sess_1",
        type=event_type,
        payload=payload,
        created_at=f"created-{event_id}",
    )
