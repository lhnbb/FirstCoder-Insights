from __future__ import annotations

import copy
import json

import pytest

from firstcoder.insights.metrics import aggregate_run_metrics
from firstcoder.insights.models import TraceRun, TraceSpan
from firstcoder.insights.report import (
    REPORT_SCHEMA_VERSION,
    build_run_report,
    render_markdown_report,
    render_text_report,
)


def test_json_report_is_stable_serializable_and_does_not_mutate_models() -> None:
    run = _example_run()
    original = copy.deepcopy(run.to_dict())
    metrics = aggregate_run_metrics(run)

    report = build_run_report(run, metrics)

    assert report["schema_version"] == REPORT_SCHEMA_VERSION
    assert report["run"] == {
        "run_id": "run_1",
        "session_id": "sess_1",
        "name": "fix | tests",
        "kind": "run",
        "status": "error",
        "stop_reason": "tool_error",
        "is_complete": True,
        "started_at": "2026-07-24T10:00:00Z",
        "ended_at": "2026-07-24T10:00:01Z",
        "duration_ms": 1000,
    }
    assert report["summary"]["provider"]["call_count"] == 1
    assert report["summary"]["provider"]["failure_count"] == 0
    assert report["summary"]["tool"]["call_count"] == 1
    assert report["summary"]["tool"]["failure_count"] == 1
    assert report["summary"]["tokens"] == {
        "input": 10,
        "output": None,
        "total": None,
    }
    assert [item["span_id"] for item in report["timeline"]] == [
        "provider_1",
        "tool_1",
        "future_1",
    ]
    assert json.loads(json.dumps(report, allow_nan=False)) == report
    assert run.to_dict() == original


def test_text_and_markdown_show_unknowns_without_turning_them_into_zero() -> None:
    run = TraceRun(
        run_id="run_open",
        name="open",
        spans=[
            TraceSpan(
                run_id="run_open",
                span_id="provider_open",
                kind="provider",
                name="chat",
                started_at="now",
                metrics={"input_tokens": 0},
            )
        ],
    )

    text = render_text_report(run)
    markdown = render_markdown_report(run)

    assert "Status: unknown" in text
    assert "Stop reason: unknown" in text
    assert "Duration: N/A" in text
    assert "Tokens: input N/A, output N/A, total N/A" in text
    assert "1. [unknown] provider/chat | start now | end N/A | duration N/A" in text
    assert "| Status | unknown |" in markdown
    assert "| 1 | unknown | provider | chat | now | N/A | N/A |" in markdown
    assert "| N/A | N/A | N/A |" in markdown


def test_markdown_escapes_table_content_and_reports_counts() -> None:
    markdown = render_markdown_report(_example_run())

    assert markdown.startswith("# FirstCoder Insights: fix \\| tests\n")
    assert "| Provider | 1 | 0 | 0 | 20 ms |" in markdown
    assert "| Tool | 1 | 1 | 0 | 12 ms |" in markdown
    assert "| 2 | error | tool | write \\| file |" in markdown


def test_empty_timeline_is_explicit() -> None:
    run = TraceRun(run_id="empty", name="empty", ended_at="done", status="success")

    assert "Span timeline:\n  (none)" in render_text_report(run)
    assert "| - | N/A | N/A | N/A | N/A | N/A | N/A |" in render_markdown_report(
        run
    )


def test_precomputed_metrics_must_belong_to_the_run() -> None:
    metrics = aggregate_run_metrics(TraceRun(run_id="other", name="other"))

    with pytest.raises(ValueError, match="same run_id"):
        build_run_report(TraceRun(run_id="run_1", name="one"), metrics)


def _example_run() -> TraceRun:
    return TraceRun(
        run_id="run_1",
        session_id="sess_1",
        name="fix | tests",
        started_at="2026-07-24T10:00:00Z",
        ended_at="2026-07-24T10:00:01Z",
        duration_ms=1000,
        status="error",
        stop_reason="tool_error",
        attributes={"future": {"nested": True}},
        spans=[
            TraceSpan(
                run_id="run_1",
                span_id="provider_1",
                kind="provider",
                name="complete",
                started_at="t1",
                ended_at="t2",
                duration_ms=20,
                status="success",
                metrics={"input_tokens": 10, "output_tokens": None},
            ),
            TraceSpan(
                run_id="run_1",
                span_id="tool_1",
                kind="tool",
                name="write | file",
                started_at="t2",
                ended_at="t3",
                duration_ms=12,
                status="error",
            ),
            TraceSpan(
                run_id="run_1",
                span_id="future_1",
                kind="future_kind",
                name="future",
                started_at="t3",
                ended_at="t4",
                duration_ms=3,
                status="future_status",
            ),
        ],
    )
