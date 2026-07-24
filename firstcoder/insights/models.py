"""Versioned, provider-neutral models for persisted trace facts."""

from __future__ import annotations

from dataclasses import dataclass, field
from enum import Enum
from typing import Any


TRACE_SCHEMA_VERSION = 1


class TraceKind(str, Enum):
    RUN = "run"
    PROVIDER = "provider"
    TOOL = "tool"
    COMPACTION = "compaction"


class TraceStatus(str, Enum):
    SUCCESS = "success"
    ERROR = "error"
    CANCELLED = "cancelled"
    WAITING = "waiting"


@dataclass(slots=True)
class TraceSpan:
    run_id: str
    span_id: str
    kind: str
    name: str
    session_id: str | None = None
    parent_span_id: str | None = None
    message_id: str | None = None
    tool_call_id: str | None = None
    started_at: str | None = None
    ended_at: str | None = None
    duration_ms: float | None = None
    status: str | None = None
    attributes: dict[str, Any] = field(default_factory=dict)
    metrics: dict[str, Any] = field(default_factory=dict)
    schema_version: int = TRACE_SCHEMA_VERSION

    @property
    def is_complete(self) -> bool:
        return self.ended_at is not None

    @classmethod
    def from_dict(cls, value: dict[str, Any]) -> "TraceSpan":
        return cls(
            schema_version=_schema_version(value.get("schema_version")),
            session_id=_optional_string(value.get("session_id")),
            run_id=str(value.get("run_id") or ""),
            span_id=str(value.get("span_id") or ""),
            parent_span_id=_optional_string(value.get("parent_span_id")),
            message_id=_optional_string(value.get("message_id")),
            tool_call_id=_optional_string(value.get("tool_call_id")),
            kind=str(value.get("kind") or ""),
            name=str(value.get("name") or ""),
            started_at=_optional_string(value.get("started_at")),
            ended_at=_optional_string(value.get("ended_at")),
            duration_ms=_optional_number(value.get("duration_ms")),
            status=_enum_value(value.get("status")),
            attributes=_mapping(value.get("attributes")),
            metrics=_mapping(value.get("metrics")),
        )

    def to_dict(self) -> dict[str, Any]:
        return {
            "schema_version": self.schema_version,
            "session_id": self.session_id,
            "run_id": self.run_id,
            "span_id": self.span_id,
            "parent_span_id": self.parent_span_id,
            "message_id": self.message_id,
            "tool_call_id": self.tool_call_id,
            "kind": _enum_value(self.kind),
            "name": self.name,
            "started_at": self.started_at,
            "ended_at": self.ended_at,
            "duration_ms": self.duration_ms,
            "status": _enum_value(self.status),
            "attributes": dict(self.attributes),
            "metrics": dict(self.metrics),
        }


@dataclass(slots=True)
class TraceRun:
    run_id: str
    name: str
    session_id: str | None = None
    kind: str = TraceKind.RUN.value
    started_at: str | None = None
    ended_at: str | None = None
    duration_ms: float | None = None
    status: str | None = None
    stop_reason: str | None = None
    attributes: dict[str, Any] = field(default_factory=dict)
    metrics: dict[str, Any] = field(default_factory=dict)
    spans: list[TraceSpan] = field(default_factory=list)
    schema_version: int = TRACE_SCHEMA_VERSION

    @property
    def is_complete(self) -> bool:
        return self.ended_at is not None

    @classmethod
    def from_dict(cls, value: dict[str, Any]) -> "TraceRun":
        raw_spans = value.get("spans")
        return cls(
            schema_version=_schema_version(value.get("schema_version")),
            session_id=_optional_string(value.get("session_id")),
            run_id=str(value.get("run_id") or ""),
            kind=str(value.get("kind") or TraceKind.RUN.value),
            name=str(value.get("name") or ""),
            started_at=_optional_string(value.get("started_at")),
            ended_at=_optional_string(value.get("ended_at")),
            duration_ms=_optional_number(value.get("duration_ms")),
            status=_enum_value(value.get("status")),
            stop_reason=_optional_string(value.get("stop_reason")),
            attributes=_mapping(value.get("attributes")),
            metrics=_mapping(value.get("metrics")),
            spans=[
                TraceSpan.from_dict(item)
                for item in raw_spans or []
                if isinstance(item, dict)
            ]
            if isinstance(raw_spans, list)
            else [],
        )

    def to_dict(self) -> dict[str, Any]:
        return {
            "schema_version": self.schema_version,
            "session_id": self.session_id,
            "run_id": self.run_id,
            "kind": _enum_value(self.kind),
            "name": self.name,
            "started_at": self.started_at,
            "ended_at": self.ended_at,
            "duration_ms": self.duration_ms,
            "status": _enum_value(self.status),
            "stop_reason": self.stop_reason,
            "attributes": dict(self.attributes),
            "metrics": dict(self.metrics),
            "spans": [span.to_dict() for span in self.spans],
        }


def _mapping(value: Any) -> dict[str, Any]:
    return dict(value) if isinstance(value, dict) else {}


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
        return TRACE_SCHEMA_VERSION


def _enum_value(value: Any) -> str | None:
    if value is None:
        return None
    if isinstance(value, Enum):
        return str(value.value)
    return str(value)
