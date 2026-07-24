"""Pure, conservative aggregation of metrics for a single trace run."""

from __future__ import annotations

import math
from dataclasses import dataclass, field
from typing import Any, Iterable

from firstcoder.insights.models import TraceKind, TraceRun, TraceSpan, TraceStatus


RUN_METRICS_SCHEMA_VERSION = 1

_KNOWN_STATUSES = frozenset(status.value for status in TraceStatus)


@dataclass(slots=True)
class CallMetrics:
    """Aggregate call facts for one span category."""

    call_count: int = 0
    failure_count: int = 0
    incomplete_count: int = 0
    unknown_status_count: int = 0
    duration_ms: float | None = 0.0

    @classmethod
    def from_dict(cls, value: dict[str, Any]) -> "CallMetrics":
        return cls(
            call_count=_integer(value.get("call_count")),
            failure_count=_integer(value.get("failure_count")),
            incomplete_count=_integer(value.get("incomplete_count")),
            unknown_status_count=_integer(value.get("unknown_status_count")),
            duration_ms=_optional_number(value.get("duration_ms")),
        )

    def to_dict(self) -> dict[str, Any]:
        return {
            "call_count": self.call_count,
            "failure_count": self.failure_count,
            "incomplete_count": self.incomplete_count,
            "unknown_status_count": self.unknown_status_count,
            "duration_ms": self.duration_ms,
        }


@dataclass(slots=True)
class ProviderMetrics(CallMetrics):
    input_tokens: int | None = 0
    output_tokens: int | None = 0
    total_tokens: int | None = 0

    @classmethod
    def from_dict(cls, value: dict[str, Any]) -> "ProviderMetrics":
        calls = CallMetrics.from_dict(value)
        return cls(
            call_count=calls.call_count,
            failure_count=calls.failure_count,
            incomplete_count=calls.incomplete_count,
            unknown_status_count=calls.unknown_status_count,
            duration_ms=calls.duration_ms,
            input_tokens=_optional_integer(value.get("input_tokens")),
            output_tokens=_optional_integer(value.get("output_tokens")),
            total_tokens=_optional_integer(value.get("total_tokens")),
        )

    def to_dict(self) -> dict[str, Any]:
        return {
            **CallMetrics.to_dict(self),
            "input_tokens": self.input_tokens,
            "output_tokens": self.output_tokens,
            "total_tokens": self.total_tokens,
        }


@dataclass(slots=True)
class ToolNameMetrics(CallMetrics):
    name: str = ""

    @classmethod
    def from_dict(cls, value: dict[str, Any]) -> "ToolNameMetrics":
        calls = CallMetrics.from_dict(value)
        return cls(
            name=str(value.get("name") or ""),
            call_count=calls.call_count,
            failure_count=calls.failure_count,
            incomplete_count=calls.incomplete_count,
            unknown_status_count=calls.unknown_status_count,
            duration_ms=calls.duration_ms,
        )

    def to_dict(self) -> dict[str, Any]:
        return {"name": self.name, **CallMetrics.to_dict(self)}


@dataclass(slots=True)
class ToolMetrics(CallMetrics):
    by_name: list[ToolNameMetrics] = field(default_factory=list)

    @classmethod
    def from_dict(cls, value: dict[str, Any]) -> "ToolMetrics":
        calls = CallMetrics.from_dict(value)
        raw_breakdown = value.get("by_name")
        return cls(
            call_count=calls.call_count,
            failure_count=calls.failure_count,
            incomplete_count=calls.incomplete_count,
            unknown_status_count=calls.unknown_status_count,
            duration_ms=calls.duration_ms,
            by_name=[
                ToolNameMetrics.from_dict(item)
                for item in raw_breakdown or []
                if isinstance(item, dict)
            ]
            if isinstance(raw_breakdown, list)
            else [],
        )

    def to_dict(self) -> dict[str, Any]:
        return {
            **CallMetrics.to_dict(self),
            "by_name": [item.to_dict() for item in self.by_name],
        }


@dataclass(slots=True)
class CompactionMetrics(CallMetrics):
    before_tokens: int | None = 0
    after_tokens: int | None = 0
    saved_tokens: int | None = 0

    @classmethod
    def from_dict(cls, value: dict[str, Any]) -> "CompactionMetrics":
        calls = CallMetrics.from_dict(value)
        return cls(
            call_count=calls.call_count,
            failure_count=calls.failure_count,
            incomplete_count=calls.incomplete_count,
            unknown_status_count=calls.unknown_status_count,
            duration_ms=calls.duration_ms,
            before_tokens=_optional_integer(value.get("before_tokens")),
            after_tokens=_optional_integer(value.get("after_tokens")),
            saved_tokens=_optional_integer(value.get("saved_tokens"), allow_negative=True),
        )

    def to_dict(self) -> dict[str, Any]:
        return {
            **CallMetrics.to_dict(self),
            "before_tokens": self.before_tokens,
            "after_tokens": self.after_tokens,
            "saved_tokens": self.saved_tokens,
        }


@dataclass(slots=True)
class RunMetrics:
    """Stable, JSON-compatible metrics derived from one ``TraceRun``."""

    run_id: str
    session_id: str | None = None
    status: str | None = None
    stop_reason: str | None = None
    is_complete: bool = False
    duration_ms: float | None = None
    provider: ProviderMetrics = field(default_factory=ProviderMetrics)
    tool: ToolMetrics = field(default_factory=ToolMetrics)
    compaction: CompactionMetrics = field(default_factory=CompactionMetrics)
    incomplete_span_count: int = 0
    unknown_kind_span_count: int = 0
    unknown_status_span_count: int = 0
    schema_version: int = RUN_METRICS_SCHEMA_VERSION

    @classmethod
    def from_dict(cls, value: dict[str, Any]) -> "RunMetrics":
        return cls(
            schema_version=_integer(
                value.get("schema_version"),
                default=RUN_METRICS_SCHEMA_VERSION,
            ),
            run_id=str(value.get("run_id") or ""),
            session_id=_optional_string(value.get("session_id")),
            status=_optional_string(value.get("status")),
            stop_reason=_optional_string(value.get("stop_reason")),
            is_complete=bool(value.get("is_complete", False)),
            duration_ms=_optional_number(value.get("duration_ms")),
            provider=ProviderMetrics.from_dict(_mapping(value.get("provider"))),
            tool=ToolMetrics.from_dict(_mapping(value.get("tool"))),
            compaction=CompactionMetrics.from_dict(_mapping(value.get("compaction"))),
            incomplete_span_count=_integer(value.get("incomplete_span_count")),
            unknown_kind_span_count=_integer(value.get("unknown_kind_span_count")),
            unknown_status_span_count=_integer(value.get("unknown_status_span_count")),
        )

    def to_dict(self) -> dict[str, Any]:
        return {
            "schema_version": self.schema_version,
            "run_id": self.run_id,
            "session_id": self.session_id,
            "status": self.status,
            "stop_reason": self.stop_reason,
            "is_complete": self.is_complete,
            "duration_ms": self.duration_ms,
            "provider": self.provider.to_dict(),
            "tool": self.tool.to_dict(),
            "compaction": self.compaction.to_dict(),
            "incomplete_span_count": self.incomplete_span_count,
            "unknown_kind_span_count": self.unknown_kind_span_count,
            "unknown_status_span_count": self.unknown_status_span_count,
        }


def aggregate_run_metrics(run: TraceRun) -> RunMetrics:
    """Derive metrics without mutating the run or writing session events.

    A total is ``None`` when any contributing span lacks that measurement.
    Empty categories have exact zero totals because they contain no calls.
    Token dimensions are aggregated independently and are never inferred from
    one another.
    """

    provider_spans = [span for span in run.spans if span.kind == TraceKind.PROVIDER.value]
    tool_spans = [span for span in run.spans if span.kind == TraceKind.TOOL.value]
    compaction_spans = [
        span for span in run.spans if span.kind == TraceKind.COMPACTION.value
    ]
    known_kinds = {
        TraceKind.PROVIDER.value,
        TraceKind.TOOL.value,
        TraceKind.COMPACTION.value,
    }

    tool_names = sorted({span.name for span in tool_spans})
    tool_breakdown = [
        ToolNameMetrics(
            name=name,
            **_call_metric_values(span for span in tool_spans if span.name == name),
        )
        for name in tool_names
    ]

    before_tokens = _sum_metric(compaction_spans, "before_tokens")
    after_tokens = _sum_metric(compaction_spans, "after_tokens")
    saved_tokens = (
        before_tokens - after_tokens
        if before_tokens is not None and after_tokens is not None
        else None
    )

    return RunMetrics(
        run_id=run.run_id,
        session_id=run.session_id,
        status=run.status,
        stop_reason=run.stop_reason,
        is_complete=run.is_complete,
        duration_ms=run.duration_ms if run.is_complete else None,
        provider=ProviderMetrics(
            **_call_metric_values(provider_spans),
            input_tokens=_sum_metric(provider_spans, "input_tokens"),
            output_tokens=_sum_metric(provider_spans, "output_tokens"),
            total_tokens=_sum_metric(provider_spans, "total_tokens"),
        ),
        tool=ToolMetrics(
            **_call_metric_values(tool_spans),
            by_name=tool_breakdown,
        ),
        compaction=CompactionMetrics(
            **_call_metric_values(compaction_spans),
            before_tokens=before_tokens,
            after_tokens=after_tokens,
            saved_tokens=saved_tokens,
        ),
        incomplete_span_count=sum(not span.is_complete for span in run.spans),
        unknown_kind_span_count=sum(span.kind not in known_kinds for span in run.spans),
        unknown_status_span_count=sum(
            span.is_complete and span.status not in _KNOWN_STATUSES for span in run.spans
        ),
    )


def _call_metric_values(spans: Iterable[TraceSpan]) -> dict[str, Any]:
    items = list(spans)
    return {
        "call_count": len(items),
        "failure_count": sum(
            span.is_complete and span.status == TraceStatus.ERROR.value for span in items
        ),
        "incomplete_count": sum(not span.is_complete for span in items),
        "unknown_status_count": sum(
            span.is_complete and span.status not in _KNOWN_STATUSES for span in items
        ),
        "duration_ms": _sum_durations(items),
    }


def _sum_durations(spans: list[TraceSpan]) -> float | None:
    if any(not span.is_complete or _optional_number(span.duration_ms) is None for span in spans):
        return None
    return sum(
        (float(span.duration_ms) for span in spans if span.duration_ms is not None),
        0.0,
    )


def _sum_metric(spans: list[TraceSpan], key: str) -> int | None:
    values: list[int] = []
    for span in spans:
        if not span.is_complete:
            return None
        value = _optional_integer(span.metrics.get(key))
        if value is None:
            return None
        values.append(value)
    return sum(values)


def _mapping(value: Any) -> dict[str, Any]:
    return dict(value) if isinstance(value, dict) else {}


def _optional_string(value: Any) -> str | None:
    return None if value is None else str(value)


def _optional_number(value: Any) -> float | None:
    if value is None or isinstance(value, bool):
        return None
    try:
        result = float(value)
    except (TypeError, ValueError):
        return None
    return result if math.isfinite(result) and result >= 0 else None


def _integer(value: Any, *, default: int = 0) -> int:
    result = _optional_integer(value)
    return default if result is None else result


def _optional_integer(value: Any, *, allow_negative: bool = False) -> int | None:
    if value is None or isinstance(value, bool):
        return None
    try:
        result = int(value)
    except (TypeError, ValueError, OverflowError):
        return None
    if isinstance(value, float) and not value.is_integer():
        return None
    if result < 0 and not allow_negative:
        return None
    return result


aggregate_run = aggregate_run_metrics
