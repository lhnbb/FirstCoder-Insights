import asyncio
import json
from dataclasses import dataclass, field
from pathlib import Path

import pytest

from firstcoder.agent.session import AgentSession
from firstcoder.app.factory import create_firstcoder_app
from firstcoder.app.runtime import AgentChatRunner, CurrentSessionState
from firstcoder.config.settings import AppConfig
from firstcoder.context.store import JsonlSessionStore
from firstcoder.input.attachments import attach_path
from firstcoder.insights.facade import SafeTraceRecorder
from firstcoder.insights.provider import TracingChatProvider
from firstcoder.insights.reader import TraceReader
from firstcoder.insights.recorder import TraceRecorder
from firstcoder.providers.base import ChatProvider
from firstcoder.providers.types import (
    ChatRequest,
    ChatResponse,
    ChatStreamEvent,
    ToolCall,
    ToolDefinition,
)
from firstcoder.tools.ask_user import create_ask_user_tool
from firstcoder.tools.types import Tool, ToolResult
from firstcoder.tools.write import create_write_tool


@dataclass
class QueueProvider(ChatProvider):
    responses: list[ChatResponse]
    requests: list[ChatRequest] = field(default_factory=list)
    before_complete: object | None = None

    @property
    def name(self) -> str:
        return "queue"

    @property
    def model(self) -> str:
        return "queue-model"

    def complete(self, request: ChatRequest) -> ChatResponse:
        self.requests.append(request)
        if callable(self.before_complete):
            self.before_complete()
        return self.responses.pop(0)


@dataclass
class QueueStreamingProvider(ChatProvider):
    responses: list[ChatResponse]
    requests: list[ChatRequest] = field(default_factory=list)
    before_stream: object | None = None

    @property
    def name(self) -> str:
        return "queue-stream"

    @property
    def model(self) -> str:
        return "queue-stream-model"

    def complete(self, request: ChatRequest) -> ChatResponse:
        raise AssertionError("streaming runner must use astream")

    async def astream(self, request: ChatRequest):
        self.requests.append(request)
        if callable(self.before_stream):
            self.before_stream()
        response = self.responses.pop(0)
        yield ChatStreamEvent(kind="message_started")
        if response.content:
            yield ChatStreamEvent(kind="text_delta", text=response.content)
        yield ChatStreamEvent(kind="message_completed", response=response)


class ErrorProvider(QueueProvider):
    def complete(self, request: ChatRequest) -> ChatResponse:
        raise RuntimeError("business failure")


class ErrorStreamingProvider(QueueStreamingProvider):
    async def astream(self, request: ChatRequest):
        yield ChatStreamEvent(kind="message_started")
        raise RuntimeError("stream failure")


def _trace_factory(session: AgentSession) -> SafeTraceRecorder:
    return SafeTraceRecorder(TraceRecorder(store=session.store, session_id=session.session_id))


def _run_completions(store: JsonlSessionStore, session_id: str):
    return [
        event.payload
        for event in store.list_events(session_id)
        if event.type == "trace_run_completed"
    ]


def _trace_events(store: JsonlSessionStore, session_id: str):
    return [
        event
        for event in store.list_events(session_id)
        if event.type.startswith("trace_")
    ]


def _runs(store: JsonlSessionStore, session_id: str):
    return TraceReader(store=store).list_runs(session_id)


def test_disabled_runner_adds_no_trace_events_and_does_not_wrap_provider(tmp_path: Path) -> None:
    store = JsonlSessionStore(tmp_path)
    session = AgentSession.create(store=store, session_id="sess_disabled", agents_md="")
    provider = QueueProvider([ChatResponse("queue", "queue-model", "ok", finish_reason="stop")])
    received = []
    downstream = received.append
    runner = AgentChatRunner(
        current_session=CurrentSessionState(session),
        provider=provider,
        tool_event_handler=downstream,
    )

    runner.run_user_turn("secret user text")
    runner.set_provider(provider, use_streaming=False)

    assert runner.provider is provider
    assert runner.loops[0].tool_event_handler is downstream
    assert _trace_events(store, session.session_id) == []


def test_sync_run_statuses_provider_wrapping_and_safe_recorder_failures(tmp_path: Path) -> None:
    store = JsonlSessionStore(tmp_path)
    session = AgentSession.create(store=store, session_id="sess_sync", agents_md="")
    provider = QueueProvider([ChatResponse("queue", "queue-model", "ok", finish_reason="stop")])
    runner = AgentChatRunner(
        current_session=CurrentSessionState(session),
        provider=provider,
        trace_recorder_factory=_trace_factory,
    )

    response = runner.run_user_turn("hello")
    replacement = QueueProvider([])
    runner.set_provider(replacement, use_streaming=False)
    wrapped = runner.provider
    runner.set_provider(runner.provider, use_streaming=False)

    assert response.content == "ok"
    assert isinstance(runner.provider, TracingChatProvider)
    assert runner.provider.wrapped is replacement
    assert runner.provider is wrapped
    assert _run_completions(store, session.session_id)[-1]["status"] == "success"
    assert _run_completions(store, session.session_id)[-1]["stop_reason"] == "stop"

    error_session = AgentSession.create(store=store, session_id="sess_sync_error", agents_md="")
    error_runner = AgentChatRunner(
        current_session=CurrentSessionState(error_session),
        provider=ErrorProvider([]),
        trace_recorder_factory=_trace_factory,
    )
    with pytest.raises(RuntimeError, match="business failure"):
        error_runner.run_user_turn("hello")
    assert _run_completions(store, error_session.session_id)[-1]["status"] == "error"

    cancelling_provider = QueueProvider(
        [ChatResponse("queue", "queue-model", "unused", finish_reason="stop")]
    )
    cancelled_session = AgentSession.create(
        store=store,
        session_id="sess_sync_cancelled",
        agents_md="",
    )
    cancelled_runner = AgentChatRunner(
        current_session=CurrentSessionState(cancelled_session),
        provider=cancelling_provider,
        trace_recorder_factory=_trace_factory,
    )
    cancelling_provider.before_complete = cancelled_runner.cancel_current_turn
    cancelled = cancelled_runner.run_user_turn("hello")
    assert cancelled.finish_reason == "interrupted"
    assert _run_completions(store, cancelled_session.session_id)[-1]["status"] == "cancelled"


def test_waiting_resume_are_separate_runs_and_trace_payload_omits_user_data(tmp_path: Path) -> None:
    store = JsonlSessionStore(tmp_path / ".firstcoder")
    clock = [0.0]

    def recorder_factory(session: AgentSession) -> SafeTraceRecorder:
        return SafeTraceRecorder(
            TraceRecorder(
                store=session.store,
                session_id=session.session_id,
                monotonic=lambda: clock[0],
            )
        )

    attachment_path = tmp_path / "attachment-secret.txt"
    attachment_path.write_text("ATTACHMENT_SECRET", encoding="utf-8")
    write_tool = create_write_tool(tmp_path)
    session = AgentSession.from_project(
        store=store,
        session_id="sess_wait",
        project_root=tmp_path,
        tools=[write_tool],
    )
    provider = QueueProvider(
        [
            ChatResponse(
                "queue",
                "queue-model",
                "",
                tool_calls=[
                        ToolCall(
                            id="call_write",
                            name="write",
                            arguments={
                                "path": "result.txt",
                                "content": "TOOL_ARGUMENT_SECRET",
                            },
                        )
                ],
                finish_reason="tool_calls",
            ),
            ChatResponse("queue", "queue-model", "done", finish_reason="stop"),
        ]
    )
    runner = AgentChatRunner(
        current_session=CurrentSessionState(session),
        provider=provider,
        trace_recorder_factory=recorder_factory,
    )

    waiting = runner.run_user_turn(
        "USER_CONTENT_SECRET",
        attachments=[attach_path(attachment_path)],
    )
    clock[0] = 10_000.0
    resumed = runner.resume_with_user_input(waiting.raw["pending_input"].id, "allow_once")

    completions = _run_completions(store, session.session_id)
    runs = _runs(store, session.session_id)
    trace_json = json.dumps(
        [event.to_dict() for event in _trace_events(store, session.session_id)],
        ensure_ascii=False,
    )
    assert resumed.content == "done"
    assert [item["status"] for item in completions] == ["waiting", "success"]
    assert [run.duration_ms for run in runs] == [0.0, 0.0]
    assert [run.attributes["resume"] for run in runs] == [False, True]
    assert [span.kind for span in runs[0].spans].count("tool") == 0
    resumed_tool_spans = [span for span in runs[1].spans if span.kind == "tool"]
    assert [
        (span.name, span.tool_call_id, span.status)
        for span in resumed_tool_spans
    ] == [("write", "call_write", "success")]
    for secret in (
        "USER_CONTENT_SECRET",
        "allow_once",
        "ATTACHMENT_SECRET",
        "TOOL_ARGUMENT_SECRET",
    ):
        assert secret not in trace_json


def test_tool_business_exception_leaves_execution_span_incomplete(
    tmp_path: Path,
    monkeypatch,
) -> None:
    store = JsonlSessionStore(tmp_path)
    session = AgentSession.create(store=store, session_id="sess_tool_error", agents_md="")
    failure = RuntimeError("SECRET_TOOL_EXCEPTION")

    tool = Tool(
        ToolDefinition(name="explode", description="fail", parameters={"type": "object"}),
        lambda **_kwargs: ToolResult("explode", True, "unused"),
    )
    monkeypatch.setattr(
        AgentSession,
        "execute_tool_call",
        lambda _self, _call: (_ for _ in ()).throw(failure),
    )
    provider = QueueProvider(
        [
            ChatResponse(
                "queue",
                "queue-model",
                "",
                tool_calls=[ToolCall("call_failure", "explode", {"secret": "argument"})],
                finish_reason="tool_calls",
            )
        ]
    )
    runner = AgentChatRunner(
        current_session=CurrentSessionState(session),
        provider=provider,
        tools=[tool],
        trace_recorder_factory=_trace_factory,
    )

    with pytest.raises(RuntimeError) as exc_info:
        runner.run_user_turn("run failing tool")

    assert exc_info.value is failure
    tool_spans = [span for span in _runs(store, session.session_id)[0].spans if span.kind == "tool"]
    assert len(tool_spans) == 1
    assert tool_spans[0].tool_call_id == "call_failure"
    assert not tool_spans[0].is_complete


@pytest.mark.anyio
async def test_streaming_run_statuses(tmp_path: Path) -> None:
    store = JsonlSessionStore(tmp_path)

    success_session = AgentSession.create(store=store, session_id="sess_stream_ok", agents_md="")
    success_runner = AgentChatRunner(
        current_session=CurrentSessionState(success_session),
        provider=QueueStreamingProvider(
            [ChatResponse("queue-stream", "queue-stream-model", "ok", finish_reason="stop")]
        ),
        use_streaming=True,
        trace_recorder_factory=_trace_factory,
    )
    assert (await success_runner.arun_user_turn("hello")).content == "ok"
    assert _run_completions(store, success_session.session_id)[-1]["status"] == "success"

    error_session = AgentSession.create(store=store, session_id="sess_stream_error", agents_md="")
    error_runner = AgentChatRunner(
        current_session=CurrentSessionState(error_session),
        provider=ErrorStreamingProvider([]),
        use_streaming=True,
        trace_recorder_factory=_trace_factory,
    )
    with pytest.raises(RuntimeError, match="stream failure"):
        await error_runner.arun_user_turn("hello")
    assert _run_completions(store, error_session.session_id)[-1]["status"] == "error"

    waiting_session = AgentSession.create(
        store=store,
        session_id="sess_stream_wait",
        agents_md="",
        tools=[create_ask_user_tool()],
    )
    waiting_runner = AgentChatRunner(
        current_session=CurrentSessionState(waiting_session),
        provider=QueueStreamingProvider(
            [
                ChatResponse(
                    "queue-stream",
                    "queue-stream-model",
                    "",
                    tool_calls=[
                        ToolCall(
                            id="call_stream_ask",
                            name="ask_user",
                            arguments={"question": "continue?", "options": ["yes"]},
                        )
                    ],
                    finish_reason="tool_calls",
                )
            ]
        ),
        use_streaming=True,
        trace_recorder_factory=_trace_factory,
    )
    await waiting_runner.arun_user_turn("hello")
    assert _run_completions(store, waiting_session.session_id)[-1]["status"] == "waiting"

    cancelling_provider = QueueStreamingProvider(
        [ChatResponse("queue-stream", "queue-stream-model", "unused", finish_reason="stop")]
    )
    cancelled_session = AgentSession.create(
        store=store,
        session_id="sess_stream_cancelled",
        agents_md="",
    )
    cancelled_runner = AgentChatRunner(
        current_session=CurrentSessionState(cancelled_session),
        provider=cancelling_provider,
        use_streaming=True,
        trace_recorder_factory=_trace_factory,
    )
    cancelling_provider.before_stream = cancelled_runner.cancel_current_turn
    cancelled = await cancelled_runner.arun_user_turn("hello")
    assert cancelled.finish_reason == "interrupted"
    assert _run_completions(store, cancelled_session.session_id)[-1]["status"] == "cancelled"


@pytest.mark.anyio
async def test_non_streaming_async_entry_reuses_single_sync_run(tmp_path: Path) -> None:
    store = JsonlSessionStore(tmp_path)
    session = AgentSession.create(store=store, session_id="sess_async_sync", agents_md="")
    runner = AgentChatRunner(
        current_session=CurrentSessionState(session),
        provider=QueueProvider(
            [ChatResponse("queue", "queue-model", "ok", finish_reason="stop")]
        ),
        use_streaming=False,
        trace_recorder_factory=_trace_factory,
    )

    assert (await runner.arun_user_turn("hello")).content == "ok"
    assert len(_runs(store, session.session_id)) == 1


@pytest.mark.anyio
async def test_streaming_resume_starts_a_new_run(tmp_path: Path) -> None:
    store = JsonlSessionStore(tmp_path)
    write_tool = create_write_tool(tmp_path)
    session = AgentSession.from_project(
        store=store,
        session_id="sess_stream_resume",
        project_root=tmp_path,
        tools=[write_tool],
    )
    provider = QueueStreamingProvider(
        [
            ChatResponse(
                "queue-stream",
                "queue-stream-model",
                "",
                tool_calls=[
                        ToolCall(
                            id="call_stream_write",
                            name="write",
                            arguments={"path": "stream.txt", "content": "hello"},
                    )
                ],
                finish_reason="tool_calls",
            ),
            ChatResponse("queue-stream", "queue-stream-model", "done", finish_reason="stop"),
        ]
    )
    runner = AgentChatRunner(
        current_session=CurrentSessionState(session),
        provider=provider,
        use_streaming=True,
        trace_recorder_factory=_trace_factory,
    )

    await runner.arun_user_turn("hello")
    await runner.aresume_with_user_input("call_stream_write", "allow_once")

    completions = _run_completions(store, session.session_id)
    runs = _runs(store, session.session_id)
    assert [item["status"] for item in completions] == ["waiting", "success"]
    assert [run.attributes["resume"] for run in runs] == [False, True]


def test_recorder_start_or_complete_failure_does_not_change_result(tmp_path: Path) -> None:
    class FailingRecorder:
        def __init__(self, operation: str) -> None:
            self.operation = operation

        def start_run(self, **_kwargs):
            if self.operation == "start":
                raise OSError("start failed")
            if self.operation == "none":
                return None
            return "run_test"

        def complete_run(self, *_args, **_kwargs):
            if self.operation == "none":
                raise AssertionError("an invalid run must not be completed")
            if self.operation == "complete":
                raise OSError("complete failed")

        def start_span(self, *_args, **_kwargs):
            return "span_test"

        def complete_span(self, *_args, **_kwargs):
            return None

    for operation in ("start", "complete", "none"):
        store = JsonlSessionStore(tmp_path / operation)
        session = AgentSession.create(
            store=store,
            session_id=f"sess_{operation}",
            agents_md="",
        )
        warnings: list[str] = []
        runner = AgentChatRunner(
            current_session=CurrentSessionState(session),
            provider=QueueProvider(
                [ChatResponse("queue", "queue-model", operation, finish_reason="stop")]
            ),
            trace_recorder_factory=lambda _session, operation=operation: SafeTraceRecorder(
                FailingRecorder(operation),
                warning_callback=warnings.append,
            ),
        )

        assert runner.run_user_turn("hello").content == operation
        assert len(warnings) == (0 if operation == "none" else 1)


def test_current_session_switch_uses_new_session_recorder(tmp_path: Path) -> None:
    store = JsonlSessionStore(tmp_path)
    first = AgentSession.create(store=store, session_id="sess_first_trace", agents_md="")
    second = AgentSession.create(store=store, session_id="sess_second_trace", agents_md="")
    state = CurrentSessionState(first)
    runner = AgentChatRunner(
        current_session=state,
        provider=QueueProvider(
            [
                ChatResponse("queue", "queue-model", "first", finish_reason="stop"),
                ChatResponse("queue", "queue-model", "second", finish_reason="stop"),
            ]
        ),
        trace_recorder_factory=_trace_factory,
    )

    runner.run_user_turn("first")
    state.set_session(second)
    runner.run_user_turn("second")

    assert len(_run_completions(store, first.session_id)) == 1
    assert len(_run_completions(store, second.session_id)) == 1


def test_factory_insights_enabled_is_explicit_and_uses_current_session(tmp_path: Path) -> None:
    disabled = create_firstcoder_app(
        project_root=tmp_path,
        data_root=tmp_path / "disabled",
        provider=QueueProvider(
            [ChatResponse("queue", "queue-model", "disabled", finish_reason="stop")]
        ),
        session_id="sess_factory_disabled",
        tools=[],
    )
    disabled.chat_runner.run_user_turn("hello")
    assert not isinstance(disabled.chat_runner.provider, TracingChatProvider)
    assert _trace_events(disabled.current_session.session.store, "sess_factory_disabled") == []

    enabled = create_firstcoder_app(
        project_root=tmp_path,
        data_root=tmp_path / "enabled",
        provider=QueueProvider(
            [ChatResponse("queue", "queue-model", "enabled", finish_reason="stop")]
        ),
        session_id="sess_factory_enabled",
        tools=[],
        insights_enabled=True,
    )
    enabled.chat_runner.run_user_turn("hello")
    assert isinstance(enabled.chat_runner.provider, TracingChatProvider)
    assert len(
        _run_completions(enabled.current_session.session.store, "sess_factory_enabled")
    ) == 1

    configured = create_firstcoder_app(
        project_root=tmp_path,
        data_root=tmp_path / "configured",
        provider=QueueProvider(
            [ChatResponse("queue", "queue-model", "configured", finish_reason="stop")]
        ),
        session_id="sess_factory_configured",
        tools=[],
        app_config=AppConfig(
            provider_name="queue",
            env={},
            global_config={"insights": {"enabled": True}},
        ),
    )
    configured.chat_runner.run_user_turn("hello")
    assert isinstance(configured.chat_runner.provider, TracingChatProvider)
    assert len(
        _run_completions(configured.current_session.session.store, "sess_factory_configured")
    ) == 1
