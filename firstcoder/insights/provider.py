"""Provider-neutral tracing decorator."""

from __future__ import annotations

import asyncio
import sys
from collections.abc import AsyncIterator
from typing import Any

from firstcoder.insights.facade import ActiveTraceRun, current_trace_run
from firstcoder.insights.models import TraceKind, TraceStatus
from firstcoder.providers.base import ChatProvider
from firstcoder.providers.errors import ProviderError, ProviderErrorKind
from firstcoder.providers.types import ChatRequest, ChatResponse, ChatStreamEvent, TokenUsage


class TracingChatProvider(ChatProvider):
    """Decorate any ``ChatProvider`` without exposing request/response content."""

    def __init__(self, provider: ChatProvider) -> None:
        self._provider = provider

    @property
    def wrapped(self) -> ChatProvider:
        return self._provider

    @property
    def name(self) -> str:
        return self._provider.name

    @property
    def model(self) -> str:
        return self._provider.model

    def __getattr__(self, name: str) -> Any:
        # Preserve optional provider surface such as ``capabilities``.
        return getattr(self._provider, name)

    def complete(self, request: ChatRequest) -> ChatResponse:
        active = current_trace_run()
        if active is None:
            return self._provider.complete(request)

        span_id = self._start_span(active, mode="sync")
        try:
            response = self._provider.complete(request)
        except BaseException as exc:
            self._finish_span(active, span_id, status=_exception_status(exc))
            raise
        self._finish_span(
            active,
            span_id,
            status=TraceStatus.SUCCESS,
            usage=response.usage,
        )
        return response

    async def acomplete(self, request: ChatRequest) -> ChatResponse:
        active = current_trace_run()
        if active is None:
            return await self._provider.acomplete(request)

        span_id = self._start_span(active, mode="async")
        try:
            response = await self._provider.acomplete(request)
        except BaseException as exc:
            self._finish_span(active, span_id, status=_exception_status(exc))
            raise
        self._finish_span(
            active,
            span_id,
            status=TraceStatus.SUCCESS,
            usage=response.usage,
        )
        return response

    async def astream(self, request: ChatRequest) -> AsyncIterator[ChatStreamEvent]:
        active = current_trace_run()
        stream = self._provider.astream(request)
        if active is None:
            try:
                async for event in stream:
                    yield event
            finally:
                await _close_stream_preserving_exception(stream)
            return

        span_id = self._start_span(active, mode="stream")
        status = TraceStatus.CANCELLED
        usage: TokenUsage | None = None
        try:
            async for event in stream:
                if event.response is not None:
                    usage = event.response.usage
                yield event
            status = TraceStatus.SUCCESS
        except BaseException as exc:
            status = _exception_status(exc)
            raise
        finally:
            try:
                await _close_stream_preserving_exception(stream)
            except BaseException:
                status = TraceStatus.ERROR
                raise
            finally:
                self._finish_span(active, span_id, status=status, usage=usage)

    def _start_span(self, active: ActiveTraceRun, *, mode: str) -> str | None:
        return active.recorder.start_span(
            active.run_id,
            kind=TraceKind.PROVIDER,
            name="complete",
            parent_span_id=active.parent_span_id,
            attributes={
                "provider": self.name,
                "model": self.model,
                "mode": mode,
            },
        )

    @staticmethod
    def _finish_span(
        active: ActiveTraceRun,
        span_id: str | None,
        *,
        status: TraceStatus,
        usage: TokenUsage | None = None,
    ) -> None:
        if span_id is None:
            return
        active.recorder.complete_span(
            active.run_id,
            span_id,
            status=status,
            metrics=_usage_metrics(usage),
        )


def _usage_metrics(usage: TokenUsage | None) -> dict[str, int | None]:
    return {
        "input_tokens": usage.input_tokens if usage is not None else None,
        "output_tokens": usage.output_tokens if usage is not None else None,
        "total_tokens": usage.total_tokens if usage is not None else None,
    }


def _exception_status(exc: BaseException) -> TraceStatus:
    if isinstance(exc, (asyncio.CancelledError, GeneratorExit)):
        return TraceStatus.CANCELLED
    if isinstance(exc, ProviderError) and exc.kind == ProviderErrorKind.USER_ABORT:
        return TraceStatus.CANCELLED
    return TraceStatus.ERROR


async def _close_stream_preserving_exception(
    stream: AsyncIterator[ChatStreamEvent],
) -> None:
    close = getattr(stream, "aclose", None)
    if close is None:
        return
    pending = sys.exception()
    try:
        await close()
    except Exception:
        if pending is None:
            raise


def trace_chat_provider(provider: ChatProvider) -> TracingChatProvider:
    """Return a tracing decorator for ``provider``."""

    if isinstance(provider, TracingChatProvider):
        return provider
    return TracingChatProvider(provider)


ChatProviderDecorator = TracingChatProvider
decorate_chat_provider = trace_chat_provider
