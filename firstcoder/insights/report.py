"""Pure presentation helpers for a single Insights trace run."""

from __future__ import annotations

import math
from typing import Any

from firstcoder.insights.metrics import RunMetrics, aggregate_run_metrics
from firstcoder.insights.models import TraceRun, TraceSpan


REPORT_SCHEMA_VERSION = 1


def build_run_report(
    run: TraceRun,
    metrics: RunMetrics | None = None,
) -> dict[str, Any]:
    """Build a stable, JSON-serializable report without changing ``run``.

    Missing measurements remain ``None`` in the machine-readable form.  When
    precomputed metrics are supplied, they must describe the same run.
    """

    summary = metrics if metrics is not None else aggregate_run_metrics(run)
    if summary.run_id != run.run_id:
        raise ValueError("metrics and run must have the same run_id")

    return {
        "schema_version": REPORT_SCHEMA_VERSION,
        "run": {
            "run_id": run.run_id,
            "session_id": run.session_id,
            "name": run.name,
            "kind": run.kind,
            "status": run.status,
            "stop_reason": run.stop_reason,
            "is_complete": run.is_complete,
            "started_at": run.started_at,
            "ended_at": run.ended_at,
            "duration_ms": summary.duration_ms,
        },
        "summary": {
            "provider": summary.provider.to_dict(),
            "tool": summary.tool.to_dict(),
            "compaction": summary.compaction.to_dict(),
            "tokens": {
                "input": summary.provider.input_tokens,
                "output": summary.provider.output_tokens,
                "total": summary.provider.total_tokens,
            },
            "incomplete_span_count": summary.incomplete_span_count,
            "unknown_kind_span_count": summary.unknown_kind_span_count,
            "unknown_status_span_count": summary.unknown_status_span_count,
        },
        "timeline": [_span_report(span) for span in run.spans],
    }


def render_text_report(
    run: TraceRun,
    metrics: RunMetrics | None = None,
) -> str:
    """Render a compact terminal report for one run."""

    report = build_run_report(run, metrics)
    run_data = report["run"]
    summary = report["summary"]
    provider = summary["provider"]
    tool = summary["tool"]
    tokens = summary["tokens"]

    lines = [
        f"FirstCoder Insights: {_display(run_data['name'])}",
        f"Run: {_display(run_data['run_id'])}",
        f"Status: {_status(run_data['status'])}",
        f"Stop reason: {_status(run_data['stop_reason'])}",
        f"Complete: {'yes' if run_data['is_complete'] else 'no'}",
        f"Duration: {_duration(run_data['duration_ms'])}",
        (
            "Provider calls: "
            f"{provider['call_count']} "
            f"(failed: {provider['failure_count']}, "
            f"incomplete: {provider['incomplete_count']})"
        ),
        (
            "Tool calls: "
            f"{tool['call_count']} "
            f"(failed: {tool['failure_count']}, "
            f"incomplete: {tool['incomplete_count']})"
        ),
        (
            "Tokens: "
            f"input {_display(tokens['input'])}, "
            f"output {_display(tokens['output'])}, "
            f"total {_display(tokens['total'])}"
        ),
        "",
        "Span timeline:",
    ]
    if not report["timeline"]:
        lines.append("  (none)")
    else:
        for index, span in enumerate(report["timeline"], start=1):
            lines.append(
                f"  {index}. [{_status(span['status'])}] "
                f"{_display(span['kind'])}/{_display(span['name'])} "
                f"| start {_display(span['started_at'])} "
                f"| end {_display(span['ended_at'])} "
                f"| duration {_duration(span['duration_ms'])}"
            )
    return "\n".join(lines)


def render_markdown_report(
    run: TraceRun,
    metrics: RunMetrics | None = None,
) -> str:
    """Render a portable Markdown report for one run."""

    report = build_run_report(run, metrics)
    run_data = report["run"]
    summary = report["summary"]
    provider = summary["provider"]
    tool = summary["tool"]
    tokens = summary["tokens"]

    lines = [
        f"# FirstCoder Insights: {_markdown(run_data['name'])}",
        "",
        "## Run",
        "",
        "| Field | Value |",
        "| --- | --- |",
        f"| Run ID | {_markdown(run_data['run_id'])} |",
        f"| Status | {_markdown(_status(run_data['status']))} |",
        f"| Stop reason | {_markdown(_status(run_data['stop_reason']))} |",
        f"| Complete | {'yes' if run_data['is_complete'] else 'no'} |",
        f"| Started | {_markdown(_display(run_data['started_at']))} |",
        f"| Ended | {_markdown(_display(run_data['ended_at']))} |",
        f"| Duration | {_markdown(_duration(run_data['duration_ms']))} |",
        "",
        "## Summary",
        "",
        "| Category | Calls | Failed | Incomplete | Duration |",
        "| --- | ---: | ---: | ---: | ---: |",
        (
            f"| Provider | {provider['call_count']} | {provider['failure_count']} | "
            f"{provider['incomplete_count']} | {_markdown(_duration(provider['duration_ms']))} |"
        ),
        (
            f"| Tool | {tool['call_count']} | {tool['failure_count']} | "
            f"{tool['incomplete_count']} | {_markdown(_duration(tool['duration_ms']))} |"
        ),
        "",
        "### Tokens",
        "",
        "| Input | Output | Total |",
        "| ---: | ---: | ---: |",
        (
            f"| {_markdown(_display(tokens['input']))} | "
            f"{_markdown(_display(tokens['output']))} | "
            f"{_markdown(_display(tokens['total']))} |"
        ),
        "",
        "## Span timeline",
        "",
        "| # | Status | Kind | Name | Started | Ended | Duration |",
        "| ---: | --- | --- | --- | --- | --- | ---: |",
    ]
    if not report["timeline"]:
        lines.append("| - | N/A | N/A | N/A | N/A | N/A | N/A |")
    else:
        for index, span in enumerate(report["timeline"], start=1):
            lines.append(
                f"| {index} | {_markdown(_status(span['status']))} | "
                f"{_markdown(_display(span['kind']))} | "
                f"{_markdown(_display(span['name']))} | "
                f"{_markdown(_display(span['started_at']))} | "
                f"{_markdown(_display(span['ended_at']))} | "
                f"{_markdown(_duration(span['duration_ms']))} |"
            )
    return "\n".join(lines) + "\n"


def _span_report(span: TraceSpan) -> dict[str, Any]:
    return {
        "span_id": span.span_id,
        "parent_span_id": span.parent_span_id,
        "message_id": span.message_id,
        "tool_call_id": span.tool_call_id,
        "kind": span.kind,
        "name": span.name,
        "status": span.status,
        "is_complete": span.is_complete,
        "started_at": span.started_at,
        "ended_at": span.ended_at,
        "duration_ms": _number(span.duration_ms) if span.is_complete else None,
    }


def _display(value: Any) -> str:
    return "N/A" if value is None or value == "" else str(value)


def _status(value: Any) -> str:
    return "unknown" if value is None or value == "" else str(value)


def _duration(value: Any) -> str:
    if value is None:
        return "N/A"
    return f"{value:g} ms" if isinstance(value, (int, float)) else f"{value} ms"


def _number(value: Any) -> float | int | None:
    if value is None or isinstance(value, bool):
        return None
    if not isinstance(value, (int, float)):
        return None
    return value if math.isfinite(value) and value >= 0 else None


def _markdown(value: Any) -> str:
    return str(value).replace("\\", "\\\\").replace("|", "\\|").replace("\n", "<br>")


build_report = build_run_report
render_text = render_text_report
render_markdown = render_markdown_report
