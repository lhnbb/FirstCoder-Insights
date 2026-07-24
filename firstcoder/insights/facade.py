"""Fail-open tracing facade and context-local active-run binding."""

from __future__ import annotations

from collections.abc import Callable, Iterator, Mapping
from contextlib import contextmanager
from contextvars import ContextVar
from dataclasses import dataclass
from enum import Enum
from threading import Lock
from typing import Any

from firstcoder.insights.recorder import TraceRecorder


WarningCallback = Callable[[str], None]


class SafeTraceRecorder:
    """Protect business code from failures in a strict ``TraceRecorder``.

    A facade instance is disabled after its first recorder failure. The first
    failure also emits one best-effort warning; failures in the warning callback
    are intentionally ignored for the same fail-open guarantee.
    """

    def __init__(
        self,
        recorder: TraceRecorder,
        *,
        enabled: bool = True,
        warning_callback: WarningCallback | None = None,
    ) -> None:
        self.recorder = recorder
        self._enabled = enabled
        self._warning_callback = warning_callback
        self._warning_emitted = False
        self._lock = Lock()

    @property
    def enabled(self) -> bool:
        with self._lock:
            return self._enabled

    @property
    def disabled(self) -> bool:
        return not self.enabled

    def start_run(
        self,
        *,
        name: str = "agent_run",
        run_id: str | None = None,
        attributes: Mapping[str, Any] | None = None,
        metrics: Mapping[str, Any] | None = None,
    ) -> str | None:
        return self._start(
            "start_run",
            name=name,
            run_id=run_id,
            attributes=attributes,
            metrics=metrics,
        )

    def complete_run(
        self,
        run_id: str,
        *,
        status: str | Enum,
        stop_reason: str | None = None,
        attributes: Mapping[str, Any] | None = None,
        metrics: Mapping[str, Any] | None = None,
    ) -> None:
        self._complete(
            "complete_run",
            run_id,
            status=status,
            stop_reason=stop_reason,
            attributes=attributes,
            metrics=metrics,
        )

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
    ) -> str | None:
        return self._start(
            "start_span",
            run_id,
            kind=kind,
            name=name,
            span_id=span_id,
            parent_span_id=parent_span_id,
            message_id=message_id,
            tool_call_id=tool_call_id,
            attributes=attributes,
            metrics=metrics,
        )

    def complete_span(
        self,
        run_id: str,
        span_id: str,
        *,
        status: str | Enum,
        attributes: Mapping[str, Any] | None = None,
        metrics: Mapping[str, Any] | None = None,
    ) -> None:
        self._complete(
            "complete_span",
            run_id,
            span_id,
            status=status,
            attributes=attributes,
            metrics=metrics,
        )

    def _start(self, method_name: str, *args: Any, **kwargs: Any) -> str | None:
        if not self.enabled:
            return None
        try:
            method = getattr(self.recorder, method_name)
            result = method(*args, **kwargs)
            return None if result is None else str(result)
        except Exception as exc:
            self._disable_after_failure(method_name, exc)
            return None

    def _complete(self, method_name: str, *args: Any, **kwargs: Any) -> None:
        if not self.enabled:
            return
        try:
            method = getattr(self.recorder, method_name)
            method(*args, **kwargs)
        except Exception as exc:
            self._disable_after_failure(method_name, exc)

    def _disable_after_failure(self, operation: str, exc: Exception) -> None:
        callback: WarningCallback | None = None
        with self._lock:
            self._enabled = False
            if not self._warning_emitted:
                self._warning_emitted = True
                callback = self._warning_callback
        if callback is not None:
            try:
                callback(
                    f"FirstCoder Insights disabled after {operation} failed: "
                    f"{type(exc).__name__}: {exc}"
                )
            except Exception:
                pass


@dataclass(frozen=True, slots=True)
class ActiveTraceRun:
    """The trace destination inherited by code in the current context."""

    recorder: SafeTraceRecorder
    run_id: str
    parent_span_id: str | None = None


_CURRENT_TRACE_RUN: ContextVar[ActiveTraceRun | None] = ContextVar(
    "firstcoder_current_trace_run",
    default=None,
)


def current_trace_run() -> ActiveTraceRun | None:
    """Return this context's active run, if tracing is usable."""

    active = _CURRENT_TRACE_RUN.get()
    if active is None or active.recorder.disabled:
        return None
    return active


@contextmanager
def bind_trace_run(
    recorder: SafeTraceRecorder,
    run_id: str,
    *,
    parent_span_id: str | None = None,
) -> Iterator[ActiveTraceRun]:
    """Bind an active run for the dynamic sync/async execution context."""

    active = ActiveTraceRun(
        recorder=recorder,
        run_id=run_id,
        parent_span_id=parent_span_id,
    )
    token = _CURRENT_TRACE_RUN.set(active)
    try:
        yield active
    finally:
        _CURRENT_TRACE_RUN.reset(token)


# Concise aliases for callers that already operate within the insights package.
SafeRecorder = SafeTraceRecorder
get_current_run = current_trace_run
bind_run = bind_trace_run
