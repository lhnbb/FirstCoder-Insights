from __future__ import annotations

import pytest

from firstcoder.insights.metrics import RunMetrics, aggregate_run_metrics
from firstcoder.insights.models import TraceRun, TraceSpan


@pytest.mark.parametrize("status", ["success", "error", "waiting", "cancelled"])
def test_run_status_and_stop_reason_are_preserved(status: str) -> None:
    run = TraceRun(
        run_id=f"run_{status}",
        name="task",
        ended_at="done",
        duration_ms=12.5,
        status=status,
        stop_reason=f"{status}_reason",
    )

    metrics = aggregate_run_metrics(run)

    assert metrics.status == status
    assert metrics.stop_reason == f"{status}_reason"
    assert metrics.is_complete
    assert metrics.duration_ms == 12.5


def test_aggregates_multiple_provider_tool_and_compaction_spans() -> None:
    run = TraceRun(
        run_id="run_1",
        session_id="sess_1",
        name="task",
        ended_at="done",
        duration_ms=40,
        status="error",
        stop_reason="tool_error",
        spans=[
            _span(
                "provider_1",
                "provider",
                "complete",
                duration_ms=10,
                metrics={"input_tokens": 100, "output_tokens": 20, "total_tokens": 120},
            ),
            _span(
                "provider_2",
                "provider",
                "complete",
                status="error",
                duration_ms=5,
                metrics={"input_tokens": 50, "output_tokens": 0, "total_tokens": 50},
            ),
            _span("tool_z", "tool", "zeta", duration_ms=3),
            _span("tool_a1", "tool", "alpha", status="error", duration_ms=2),
            _span("tool_a2", "tool", "alpha", status="cancelled", duration_ms=4),
            _span(
                "compact_1",
                "compaction",
                "context",
                duration_ms=1,
                metrics={"before_tokens": 1000, "after_tokens": 600},
            ),
            _span(
                "compact_2",
                "compaction",
                "context",
                duration_ms=2,
                metrics={"before_tokens": 600, "after_tokens": 500},
            ),
        ],
    )

    metrics = aggregate_run_metrics(run)

    assert metrics.provider.to_dict() == {
        "call_count": 2,
        "failure_count": 1,
        "incomplete_count": 0,
        "unknown_status_count": 0,
        "duration_ms": 15.0,
        "input_tokens": 150,
        "output_tokens": 20,
        "total_tokens": 170,
    }
    assert metrics.tool.call_count == 3
    assert metrics.tool.failure_count == 1
    assert metrics.tool.duration_ms == 9.0
    assert [item.name for item in metrics.tool.by_name] == ["alpha", "zeta"]
    assert metrics.tool.by_name[0].call_count == 2
    assert metrics.tool.by_name[0].failure_count == 1
    assert metrics.tool.by_name[0].duration_ms == 6.0
    assert metrics.compaction.call_count == 2
    assert metrics.compaction.duration_ms == 3.0
    assert metrics.compaction.before_tokens == 1600
    assert metrics.compaction.after_tokens == 1100
    assert metrics.compaction.saved_tokens == 500


def test_missing_and_zero_token_usage_remain_distinct_without_inference() -> None:
    run = TraceRun(
        run_id="run_partial",
        name="task",
        ended_at="done",
        status="success",
        spans=[
            _span(
                "provider_zero",
                "provider",
                "complete",
                duration_ms=None,
                metrics={
                    "input_tokens": 0,
                    "output_tokens": None,
                    "total_tokens": 0,
                },
            )
        ],
    )

    metrics = aggregate_run_metrics(run)

    assert metrics.provider.input_tokens == 0
    assert metrics.provider.output_tokens is None
    assert metrics.provider.total_tokens == 0
    assert metrics.provider.duration_ms is None


def test_incomplete_and_unknown_spans_are_explicit_and_do_not_add_precision() -> None:
    run = TraceRun(
        run_id="run_open",
        name="task",
        duration_ms=99,
        spans=[
            TraceSpan(
                run_id="run_open",
                span_id="provider_open",
                kind="provider",
                name="complete",
                started_at="start",
                duration_ms=5,
                metrics={"input_tokens": 10, "output_tokens": 2, "total_tokens": 12},
            ),
            _span(
                "tool_future_status",
                "tool",
                "read",
                status="future_status",
                duration_ms=7,
            ),
            _span("future_kind", "future_kind", "future", duration_ms=3),
        ],
    )

    metrics = aggregate_run_metrics(run)

    assert not metrics.is_complete
    assert metrics.duration_ms is None
    assert metrics.incomplete_span_count == 1
    assert metrics.unknown_kind_span_count == 1
    assert metrics.unknown_status_span_count == 1
    assert metrics.provider.incomplete_count == 1
    assert metrics.provider.duration_ms is None
    assert metrics.provider.input_tokens is None
    assert metrics.provider.output_tokens is None
    assert metrics.provider.total_tokens is None
    assert metrics.tool.unknown_status_count == 1
    assert metrics.tool.failure_count == 0


def test_compaction_partial_usage_and_metrics_serialization_round_trip() -> None:
    run = TraceRun(
        run_id="run_round_trip",
        name="task",
        ended_at="done",
        status="waiting",
        spans=[
            _span(
                "compact_partial",
                "compaction",
                "context",
                duration_ms=2,
                metrics={"before_tokens": 800},
            ),
            _span("tool_b", "tool", "b", duration_ms=1),
            _span("tool_a", "tool", "a", duration_ms=1),
        ],
    )

    metrics = aggregate_run_metrics(run)
    serialized = metrics.to_dict()

    assert metrics.compaction.before_tokens == 800
    assert metrics.compaction.after_tokens is None
    assert metrics.compaction.saved_tokens is None
    assert [item["name"] for item in serialized["tool"]["by_name"]] == ["a", "b"]
    assert RunMetrics.from_dict(serialized).to_dict() == serialized


def _span(
    span_id: str,
    kind: str,
    name: str,
    *,
    status: str = "success",
    duration_ms: float | None,
    metrics: dict[str, int | None] | None = None,
) -> TraceSpan:
    return TraceSpan(
        run_id="run_1",
        span_id=span_id,
        kind=kind,
        name=name,
        started_at="start",
        ended_at="done",
        duration_ms=duration_ms,
        status=status,
        metrics=metrics or {},
    )
