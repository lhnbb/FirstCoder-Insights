"""Local trace facts and replay helpers for FirstCoder Insights."""

from firstcoder.insights.facade import (
    ActiveTraceRun,
    SafeRecorder,
    SafeTraceRecorder,
    bind_run,
    bind_trace_run,
    current_trace_run,
    get_current_run,
)
from firstcoder.insights.metrics import (
    RUN_METRICS_SCHEMA_VERSION,
    CallMetrics,
    CompactionMetrics,
    ProviderMetrics,
    RunMetrics,
    ToolMetrics,
    ToolNameMetrics,
    aggregate_run,
    aggregate_run_metrics,
)
from firstcoder.insights.models import (
    TRACE_SCHEMA_VERSION,
    TraceKind,
    TraceRun,
    TraceSpan,
    TraceStatus,
)
from firstcoder.insights.reader import Reader, TraceReader
from firstcoder.insights.report import (
    REPORT_SCHEMA_VERSION,
    build_report,
    build_run_report,
    render_markdown,
    render_markdown_report,
    render_text,
    render_text_report,
)
from firstcoder.insights.recorder import Recorder, TraceRecorder
from firstcoder.insights.provider import (
    ChatProviderDecorator,
    TracingChatProvider,
    decorate_chat_provider,
    trace_chat_provider,
)
from firstcoder.insights.tool_execution import (
    ToolExecutionEventHandler,
    TracingToolExecutionHandler,
    decorate_tool_event_handler,
    trace_tool_execution_events,
)

__all__ = [
    "ActiveTraceRun",
    "ChatProviderDecorator",
    "RUN_METRICS_SCHEMA_VERSION",
    "REPORT_SCHEMA_VERSION",
    "TRACE_SCHEMA_VERSION",
    "CallMetrics",
    "CompactionMetrics",
    "ProviderMetrics",
    "RunMetrics",
    "TraceKind",
    "Reader",
    "Recorder",
    "SafeRecorder",
    "SafeTraceRecorder",
    "TraceReader",
    "TraceRecorder",
    "TraceRun",
    "TraceSpan",
    "TraceStatus",
    "TracingChatProvider",
    "TracingToolExecutionHandler",
    "ToolExecutionEventHandler",
    "ToolMetrics",
    "ToolNameMetrics",
    "aggregate_run",
    "aggregate_run_metrics",
    "build_report",
    "build_run_report",
    "bind_run",
    "bind_trace_run",
    "current_trace_run",
    "decorate_chat_provider",
    "decorate_tool_event_handler",
    "get_current_run",
    "render_markdown",
    "render_markdown_report",
    "render_text",
    "render_text_report",
    "trace_chat_provider",
    "trace_tool_execution_events",
]
