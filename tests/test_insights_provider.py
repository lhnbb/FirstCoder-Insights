from __future__ import annotations

import asyncio
import json
from collections.abc import AsyncIterator
from pathlib import Path

import pytest

from firstcoder.context.events import SessionEvent
from firstcoder.context.store import JsonlSessionStore
from firstcoder.insights.facade import SafeTraceRecorder, bind_trace_run, current_trace_run
from firstcoder.insights.provider import TracingChatProvider
from firstcoder.insights.reader import TraceReader
from firstcoder.insights.recorder import TraceRecorder
from firstcoder.providers.base import ChatProvider
from firstcoder.providers.types import (
    ChatMessage,
    ChatRequest,
    ChatResponse,
    ChatStreamEvent,
    ProviderCapabilities,
    TokenUsage,
)


class FakeProvider(ChatProvider):
    def __init__(
        self,
        *,
        response: ChatResponse | None = None,
        error: BaseException | None = None,
        stream_error: BaseException | None = None,
    ) -> None:
        self.response = response or _response()
        self.error = error
        self.stream_error = stream_error
        self.calls: list[tuple[str, ChatRequest]] = []
        self.capabilities = ProviderCapabilities(supports_streaming=True)
        self.stream_close_count = 0

    @property
    def name(self) -> str:
        return "fake-provider"

    @property
    def model(self) -> str:
        return "fake-model"

    def complete(self, request: ChatRequest) -> ChatResponse:
        self.calls.append(("sync", request))
        if self.error is not None:
            raise self.error
        return self.response

    async def acomplete(self, request: ChatRequest) -> ChatResponse:
        self.calls.append(("async", request))
        await asyncio.sleep(0)
        if self.error is not None:
            raise self.error
        return self.response

    async def astream(self, request: ChatRequest) -> AsyncIterator[ChatStreamEvent]:
        self.calls.append(("stream", request))
        try:
            yield ChatStreamEvent(kind="message_started")
            if self.stream_error is not None:
                raise self.stream_error
            yield ChatStreamEvent(kind="text_delta", text="private response")
            yield ChatStreamEvent(kind="message_completed", response=self.response)
        finally:
            self.stream_close_count += 1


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


class BlockingStreamProvider(FakeProvider):
    async def astream(self, request: ChatRequest) -> AsyncIterator[ChatStreamEvent]:
        self.calls.append(("stream", request))
        try:
            yield ChatStreamEvent(kind="message_started")
            await asyncio.Event().wait()
        finally:
            self.stream_close_count += 1


class BlockingCompleteProvider(FakeProvider):
    def __init__(self) -> None:
        super().__init__()
        self.acomplete_started = asyncio.Event()

    async def acomplete(self, request: ChatRequest) -> ChatResponse:
        self.calls.append(("async", request))
        self.acomplete_started.set()
        await asyncio.Event().wait()
        raise AssertionError("unreachable")


class FailingCloseIterator:
    def __init__(self, iteration_error: Exception) -> None:
        self.iteration_error = iteration_error

    def __aiter__(self) -> FailingCloseIterator:
        return self

    async def __anext__(self) -> ChatStreamEvent:
        raise self.iteration_error

    async def aclose(self) -> None:
        raise OSError("secondary cleanup failure")


class CleanupFailingProvider(FakeProvider):
    def __init__(self, iteration_error: Exception) -> None:
        super().__init__()
        self.iterator = FailingCloseIterator(iteration_error)

    def astream(self, request: ChatRequest) -> AsyncIterator[ChatStreamEvent]:  # type: ignore[override]
        self.calls.append(("stream", request))
        return self.iterator


def test_disabled_and_no_active_run_are_zero_event_passthrough(tmp_path: Path) -> None:
    store = JsonlSessionStore(tmp_path)
    safe = SafeTraceRecorder(TraceRecorder(store=store, session_id="sess"), enabled=False)
    underlying = FakeProvider()
    provider = TracingChatProvider(underlying)
    request = _request()

    assert provider.complete(request) is underlying.response
    with bind_trace_run(safe, "run_disabled"):
        assert provider.complete(request) is underlying.response

    assert underlying.calls == [("sync", request), ("sync", request)]
    assert store.list_events("sess") == []
    assert provider.capabilities is underlying.capabilities


def test_sync_and_async_success_record_usage(tmp_path: Path) -> None:
    store, safe = _active_recorder(tmp_path, "run_usage")
    underlying = FakeProvider()
    provider = TracingChatProvider(underlying)

    async def call_async() -> ChatResponse:
        with bind_trace_run(safe, "run_usage"):
            return await provider.acomplete(_request())

    with bind_trace_run(safe, "run_usage"):
        assert provider.complete(_request()) is underlying.response
    assert asyncio.run(call_async()) is underlying.response

    spans = TraceReader(store=store).get_run("sess", "run_usage").spans  # type: ignore[union-attr]
    assert [(span.status, span.metrics) for span in spans] == [
        (
            "success",
            {"input_tokens": 11, "output_tokens": 7, "total_tokens": 18},
        ),
        (
            "success",
            {"input_tokens": 11, "output_tokens": 7, "total_tokens": 18},
        ),
    ]
    assert [span.attributes["mode"] for span in spans] == ["sync", "async"]


def test_provider_error_is_recorded_and_raised_by_identity(tmp_path: Path) -> None:
    store, safe = _active_recorder(tmp_path, "run_error")
    error = RuntimeError("provider-private-error")
    provider = TracingChatProvider(FakeProvider(error=error))

    with bind_trace_run(safe, "run_error"):
        with pytest.raises(RuntimeError) as exc_info:
            provider.complete(_request())

    assert exc_info.value is error
    span = TraceReader(store=store).get_run("sess", "run_error").spans[0]  # type: ignore[union-attr]
    assert span.status == "error"
    assert span.metrics == {
        "input_tokens": None,
        "output_tokens": None,
        "total_tokens": None,
    }


@pytest.mark.parametrize("event_type", ["trace_span_started", "trace_span_completed"])
def test_recorder_failure_is_fail_open_and_warns_once(
    tmp_path: Path,
    event_type: str,
) -> None:
    store = FailingStore(tmp_path, event_type)
    strict = TraceRecorder(store=store, session_id="sess")
    strict.start_run(run_id="run_failure")
    warnings: list[str] = []
    safe = SafeTraceRecorder(strict, warning_callback=warnings.append)
    provider = TracingChatProvider(FakeProvider())

    with bind_trace_run(safe, "run_failure"):
        first = provider.complete(_request())
        second = provider.complete(_request())

    assert first.content == second.content == "private response"
    assert safe.disabled
    assert len(warnings) == 1
    assert store.failure_count == 1


def test_recorder_complete_failure_does_not_replace_provider_error(tmp_path: Path) -> None:
    store = FailingStore(tmp_path, "trace_span_completed")
    strict = TraceRecorder(store=store, session_id="sess")
    strict.start_run(run_id="run_both_fail")
    safe = SafeTraceRecorder(strict)
    error = LookupError("original provider error")
    provider = TracingChatProvider(FakeProvider(error=error))

    with bind_trace_run(safe, "run_both_fail"):
        with pytest.raises(LookupError) as exc_info:
            provider.complete(_request())

    assert exc_info.value is error
    assert safe.disabled


def test_recorder_keyboard_interrupt_propagates_without_warning(tmp_path: Path) -> None:
    store = FailingStore(tmp_path, "unused")
    strict = TraceRecorder(store=store, session_id="sess")
    strict.start_run(run_id="run_interrupt")
    warnings: list[str] = []
    safe = SafeTraceRecorder(strict, warning_callback=warnings.append)
    provider = TracingChatProvider(FakeProvider())

    def interrupt(
        _event: SessionEvent,
        *,
        maintain_index: bool = True,
    ) -> None:
        del maintain_index
        raise KeyboardInterrupt("stop process")

    store.append_event = interrupt  # type: ignore[method-assign]
    with bind_trace_run(safe, "run_interrupt"):
        with pytest.raises(KeyboardInterrupt, match="stop process"):
            provider.complete(_request())

    assert warnings == []
    assert safe.enabled


def test_async_contexts_do_not_mix_run_ids(tmp_path: Path) -> None:
    store = JsonlSessionStore(tmp_path)
    strict = TraceRecorder(store=store, session_id="sess")
    strict.start_run(run_id="run_a")
    strict.start_run(run_id="run_b")
    safe = SafeTraceRecorder(strict)
    provider = TracingChatProvider(FakeProvider())

    async def one(run_id: str) -> str:
        with bind_trace_run(safe, run_id):
            await asyncio.sleep(0)
            assert current_trace_run() is not None
            assert current_trace_run().run_id == run_id  # type: ignore[union-attr]
            await provider.acomplete(_request())
            return run_id

    async def together() -> list[str]:
        return list(await asyncio.gather(one("run_a"), one("run_b")))

    assert asyncio.run(together()) == ["run_a", "run_b"]
    assert [span.run_id for span in TraceReader(store=store).get_run("sess", "run_a").spans] == [  # type: ignore[union-attr]
        "run_a"
    ]
    assert [span.run_id for span in TraceReader(store=store).get_run("sess", "run_b").spans] == [  # type: ignore[union-attr]
        "run_b"
    ]


def test_nested_run_binding_restores_outer_and_clears_after_exception(
    tmp_path: Path,
) -> None:
    store = JsonlSessionStore(tmp_path)
    safe = SafeTraceRecorder(TraceRecorder(store=store, session_id="sess"))

    assert current_trace_run() is None
    with pytest.raises(RuntimeError, match="leave outer"):
        with bind_trace_run(safe, "run_outer"):
            assert current_trace_run() is not None
            assert current_trace_run().run_id == "run_outer"  # type: ignore[union-attr]
            with bind_trace_run(safe, "run_inner"):
                assert current_trace_run() is not None
                assert current_trace_run().run_id == "run_inner"  # type: ignore[union-attr]
            assert current_trace_run() is not None
            assert current_trace_run().run_id == "run_outer"  # type: ignore[union-attr]
            raise RuntimeError("leave outer")
    assert current_trace_run() is None


def test_stream_success_error_and_early_close_complete_once(tmp_path: Path) -> None:
    store = JsonlSessionStore(tmp_path)
    strict = TraceRecorder(store=store, session_id="sess")
    for run_id in ("run_success", "run_error", "run_close"):
        strict.start_run(run_id=run_id)
    safe = SafeTraceRecorder(strict)

    async def exercise() -> None:
        with bind_trace_run(safe, "run_success"):
            events = [
                event
                async for event in TracingChatProvider(FakeProvider()).astream(_request())
            ]
            assert events[-1].response is not None

        stream_error = ValueError("stream failed")
        with bind_trace_run(safe, "run_error"):
            with pytest.raises(ValueError) as exc_info:
                async for _ in TracingChatProvider(
                    FakeProvider(stream_error=stream_error)
                ).astream(_request()):
                    pass
            assert exc_info.value is stream_error

        with bind_trace_run(safe, "run_close"):
            closing_provider = FakeProvider()
            stream = TracingChatProvider(closing_provider).astream(_request())
            await anext(stream)
            await stream.aclose()
            assert closing_provider.stream_close_count == 1

    asyncio.run(exercise())

    reader = TraceReader(store=store)
    assert [span.status for span in reader.get_run("sess", "run_success").spans] == ["success"]  # type: ignore[union-attr]
    assert [span.status for span in reader.get_run("sess", "run_error").spans] == ["error"]  # type: ignore[union-attr]
    assert [span.status for span in reader.get_run("sess", "run_close").spans] == ["cancelled"]  # type: ignore[union-attr]
    success = reader.get_run("sess", "run_success").spans[0]  # type: ignore[union-attr]
    assert success.metrics["total_tokens"] == 18


def test_stream_task_cancellation_completes_once_as_cancelled(tmp_path: Path) -> None:
    store, safe = _active_recorder(tmp_path, "run_cancel")
    underlying = BlockingStreamProvider()
    provider = TracingChatProvider(underlying)
    started = asyncio.Event()

    async def consume() -> None:
        with bind_trace_run(safe, "run_cancel"):
            async for _ in provider.astream(_request()):
                started.set()

    async def cancel_consumer() -> None:
        task = asyncio.create_task(consume())
        await started.wait()
        await asyncio.sleep(0)
        task.cancel()
        with pytest.raises(asyncio.CancelledError):
            await task

    asyncio.run(cancel_consumer())

    spans = TraceReader(store=store).get_run("sess", "run_cancel").spans  # type: ignore[union-attr]
    assert [span.status for span in spans] == ["cancelled"]
    assert underlying.stream_close_count == 1


def test_stream_cleanup_failure_does_not_replace_iteration_error(
    tmp_path: Path,
) -> None:
    store, safe = _active_recorder(tmp_path, "run_cleanup_error")
    iteration_error = ValueError("original iteration error")
    provider = TracingChatProvider(CleanupFailingProvider(iteration_error))

    async def consume() -> None:
        with bind_trace_run(safe, "run_cleanup_error"):
            with pytest.raises(ValueError) as exc_info:
                async for _ in provider.astream(_request()):
                    pass
            assert exc_info.value is iteration_error

    asyncio.run(consume())

    spans = TraceReader(store=store).get_run("sess", "run_cleanup_error").spans  # type: ignore[union-attr]
    assert len(spans) == 1
    assert spans[0].status == "error"


def test_acomplete_task_cancellation_is_propagated_and_recorded_once(
    tmp_path: Path,
) -> None:
    store, safe = _active_recorder(tmp_path, "run_async_cancel")
    underlying = BlockingCompleteProvider()
    provider = TracingChatProvider(underlying)

    async def call() -> None:
        with bind_trace_run(safe, "run_async_cancel"):
            await provider.acomplete(_request())

    async def cancel_call() -> None:
        task = asyncio.create_task(call())
        await underlying.acomplete_started.wait()
        task.cancel()
        with pytest.raises(asyncio.CancelledError):
            await task

    asyncio.run(cancel_call())

    spans = TraceReader(store=store).get_run("sess", "run_async_cancel").spans  # type: ignore[union-attr]
    assert len(spans) == 1
    assert spans[0].status == "cancelled"


def test_trace_never_persists_provider_content_or_raw(tmp_path: Path) -> None:
    store, safe = _active_recorder(tmp_path, "run_private")
    request = _request()
    response = _response()
    provider = TracingChatProvider(FakeProvider(response=response))

    with bind_trace_run(safe, "run_private"):
        provider.complete(request)

    serialized = json.dumps(
        [event.to_dict() for event in store.list_events("sess")],
        ensure_ascii=False,
    )
    for secret in (
        "private prompt",
        "private response",
        "secret-tool-description",
        "secret argument",
        "secret raw",
    ):
        assert secret not in serialized


def _active_recorder(
    root: Path,
    run_id: str,
) -> tuple[JsonlSessionStore, SafeTraceRecorder]:
    store = JsonlSessionStore(root)
    strict = TraceRecorder(store=store, session_id="sess")
    strict.start_run(run_id=run_id)
    return store, SafeTraceRecorder(strict)


def _request() -> ChatRequest:
    return ChatRequest(
        messages=[ChatMessage(role="user", content="private prompt")],
        tools=[],
        extra_body={"tool_arguments": "secret argument"},
    )


def _response() -> ChatResponse:
    return ChatResponse(
        provider="fake-provider",
        model="fake-model",
        content="private response",
        usage=TokenUsage(input_tokens=11, output_tokens=7, total_tokens=18),
        raw={"body": "secret raw", "tool": "secret-tool-description"},
    )
