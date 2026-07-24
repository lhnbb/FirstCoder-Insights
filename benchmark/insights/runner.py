"""Measure FirstCoder Agent execution with Insights tracing off and on."""

from __future__ import annotations

import argparse
import json
import math
import platform
import statistics
import sys
import tempfile
import time
from dataclasses import asdict, dataclass
from pathlib import Path
from typing import Any, Literal

PROJECT_ROOT = Path(__file__).resolve().parents[2]
if str(PROJECT_ROOT) not in sys.path:
    sys.path.insert(0, str(PROJECT_ROOT))

from firstcoder.agent.session import AgentSession
from firstcoder.app.runtime import AgentChatRunner, CurrentSessionState
from firstcoder.context.store import JsonlSessionStore
from firstcoder.insights.facade import SafeTraceRecorder
from firstcoder.insights.recorder import TraceRecorder
from firstcoder.providers.base import ChatProvider
from firstcoder.providers.types import ChatRequest, ChatResponse, ToolCall, ToolDefinition
from firstcoder.tools.types import Tool, ToolResult


SCHEMA_VERSION = 1
DEFAULT_OUTPUT = "benchmark/insights/results/trace_ab.json"
ARTIFACT_CONTENT = "FirstCoder Insights benchmark artifact\n"


@dataclass(frozen=True, slots=True)
class BenchmarkConfig:
    iterations: int = 20
    warmup: int = 3
    provider_delay_ms: float = 100.0
    tool_delay_ms: float = 25.0
    max_overhead_percent: float | None = None

    def validate(self) -> None:
        if self.iterations < 1:
            raise ValueError("iterations must be at least 1")
        if self.warmup < 0:
            raise ValueError("warmup must be non-negative")
        if self.provider_delay_ms < 0:
            raise ValueError("provider delay must be non-negative")
        if self.tool_delay_ms < 0:
            raise ValueError("tool delay must be non-negative")
        if self.max_overhead_percent is not None and self.max_overhead_percent < 0:
            raise ValueError("max overhead percent must be non-negative")


@dataclass(frozen=True, slots=True)
class Sample:
    iteration: int
    order: int
    condition: Literal["off", "on"]
    elapsed_ns: int
    trace_event_count: int
    trace_jsonl_bytes: int


@dataclass(slots=True)
class _PreparedRun:
    runner: AgentChatRunner
    provider: "_SyntheticProvider"
    store: JsonlSessionStore
    session_id: str
    workspace: Path
    tool_results: list[ToolResult]
    warnings: list[str]


class _SyntheticProvider(ChatProvider):
    def __init__(self, delay_ms: float) -> None:
        self.delay_seconds = delay_ms / 1000.0
        self.requests: list[ChatRequest] = []
        self._responses = [
            ChatResponse(
                provider=self.name,
                model=self.model,
                content="",
                tool_calls=[
                    ToolCall(
                        id="call_write_artifact",
                        name="benchmark_write",
                        arguments={"content": ARTIFACT_CONTENT},
                    )
                ],
                finish_reason="tool_calls",
            ),
            ChatResponse(
                provider=self.name,
                model=self.model,
                content="artifact ready",
                finish_reason="stop",
            ),
        ]

    @property
    def name(self) -> str:
        return "insights-fake"

    @property
    def model(self) -> str:
        return "deterministic-local"

    def complete(self, request: ChatRequest) -> ChatResponse:
        self.requests.append(request)
        if self.delay_seconds:
            time.sleep(self.delay_seconds)
        if not self._responses:
            raise AssertionError("synthetic provider received more than two calls")
        return self._responses.pop(0)


class _FailingRecorder:
    def start_run(self, **_kwargs: Any) -> str:
        raise OSError("synthetic trace persistence failure")


def calculate_statistics(samples_ns: list[int]) -> dict[str, float]:
    if not samples_ns:
        raise ValueError("at least one sample is required")
    ordered = sorted(samples_ns)
    p95_index = max(0, math.ceil(0.95 * len(ordered)) - 1)
    return {
        "median_ns": float(statistics.median(ordered)),
        "p95_ns": float(ordered[p95_index]),
    }


def summarize_samples(samples: list[Sample]) -> dict[str, Any]:
    grouped = {
        condition: [sample for sample in samples if sample.condition == condition]
        for condition in ("off", "on")
    }
    if not grouped["off"] or not grouped["on"]:
        raise ValueError("both off and on samples are required")

    off_stats = calculate_statistics([sample.elapsed_ns for sample in grouped["off"]])
    on_stats = calculate_statistics([sample.elapsed_ns for sample in grouped["on"]])
    absolute_ns = on_stats["median_ns"] - off_stats["median_ns"]
    percent = (
        absolute_ns / off_stats["median_ns"] * 100.0
        if off_stats["median_ns"] > 0
        else None
    )

    conditions: dict[str, Any] = {}
    for condition in ("off", "on"):
        condition_samples = grouped[condition]
        stats = off_stats if condition == "off" else on_stats
        conditions[condition] = {
            **stats,
            "median_ms": stats["median_ns"] / 1_000_000.0,
            "p95_ms": stats["p95_ns"] / 1_000_000.0,
            "trace_event_count_per_run": statistics.mean(
                sample.trace_event_count for sample in condition_samples
            ),
            "trace_jsonl_bytes_per_run": statistics.mean(
                sample.trace_jsonl_bytes for sample in condition_samples
            ),
        }

    return {
        "conditions": conditions,
        "absolute_overhead_ns": absolute_ns,
        "absolute_overhead_ms": absolute_ns / 1_000_000.0,
        "percent_overhead": percent,
    }


def run_benchmark(config: BenchmarkConfig, *, work_root: str | Path) -> dict[str, Any]:
    config.validate()
    root = Path(work_root)
    root.mkdir(parents=True, exist_ok=True)

    reference_semantics: dict[str, Any] | None = None
    warmup_semantics_match = True
    for iteration in range(config.warmup):
        for order, condition in enumerate(_condition_order(iteration)):
            outcome, _sample = _run_one(
                config,
                root=root,
                phase="warmup",
                iteration=iteration,
                order=order,
                condition=condition,
            )
            if reference_semantics is None:
                reference_semantics = outcome
            warmup_semantics_match &= outcome == reference_semantics

    samples: list[Sample] = []
    measured_semantics_match = True
    for iteration in range(config.iterations):
        for order, condition in enumerate(_condition_order(iteration)):
            outcome, sample = _run_one(
                config,
                root=root,
                phase="measured",
                iteration=iteration,
                order=order,
                condition=condition,
            )
            if reference_semantics is None:
                reference_semantics = outcome
            measured_semantics_match &= outcome == reference_semantics
            samples.append(sample)

    if not warmup_semantics_match or not measured_semantics_match:
        raise AssertionError("Insights off/on changed the synthetic task's business semantics")

    failure_outcome, failure_warning_count = _run_failure_degradation_check(
        config,
        root=root,
    )
    failure_semantics_match = failure_outcome == reference_semantics
    if not failure_semantics_match:
        raise AssertionError("safe-facade failure changed the synthetic task's business semantics")

    summary = summarize_samples(samples)
    threshold = config.max_overhead_percent
    percent = summary["percent_overhead"]
    gate_passed = threshold is None or (percent is not None and percent <= threshold)
    clock = time.get_clock_info("perf_counter")
    return {
        "schema_version": SCHEMA_VERSION,
        "benchmark": "firstcoder_insights_trace_ab",
        "config": asdict(config),
        "measurement": {
            "clock": "perf_counter_ns",
            "timed_region": "AgentChatRunner.run_user_turn only",
            "order": "pair order alternates each iteration",
        },
        "environment": {
            "python": platform.python_version(),
            "platform": platform.platform(),
            "processor": platform.processor(),
            "perf_counter_resolution_ns": round(clock.resolution * 1_000_000_000),
        },
        "raw_samples": [asdict(sample) for sample in samples],
        "summary": summary,
        "semantics": {
            "warmup_match": warmup_semantics_match,
            "measured_off_on_match": measured_semantics_match,
            "provider_calls_per_run": reference_semantics["provider_call_count"],
            "tool_executions_per_run": len(reference_semantics["tool_results"]),
            "final_artifact_content": reference_semantics["final_artifact"],
        },
        "failure_degradation": {
            "scenario": "SafeTraceRecorder disables after start_run persistence failure",
            "business_semantics_match": failure_semantics_match,
            "warning_count": failure_warning_count,
        },
        "gate": {
            "configured": threshold is not None,
            "max_overhead_percent": threshold,
            "passed": gate_passed,
        },
    }


def write_report(path: str | Path, report: dict[str, Any]) -> None:
    destination = Path(path)
    destination.parent.mkdir(parents=True, exist_ok=True)
    destination.write_text(
        json.dumps(report, ensure_ascii=False, indent=2, sort_keys=True) + "\n",
        encoding="utf-8",
    )


def _condition_order(iteration: int) -> tuple[Literal["off", "on"], Literal["off", "on"]]:
    return ("off", "on") if iteration % 2 == 0 else ("on", "off")


def _run_one(
    config: BenchmarkConfig,
    *,
    root: Path,
    phase: str,
    iteration: int,
    order: int,
    condition: Literal["off", "on"],
) -> tuple[dict[str, Any], Sample]:
    prepared = _prepare_run(
        config,
        sample_root=root / f"{phase}-{iteration:04d}-{order}-{condition}",
        condition=condition,
    )
    started_ns = time.perf_counter_ns()
    response = prepared.runner.run_user_turn("create the deterministic benchmark artifact")
    elapsed_ns = time.perf_counter_ns() - started_ns
    semantics = _semantic_signature(prepared, response)
    trace_count, trace_bytes = _trace_storage_metrics(
        prepared.store,
        prepared.session_id,
    )
    if condition == "on" and trace_count != 8:
        raise AssertionError(f"expected 8 Run/Provider/Tool trace events, got {trace_count}")
    if condition == "off" and (trace_count != 0 or trace_bytes != 0):
        raise AssertionError("disabled Insights unexpectedly persisted trace data")
    return semantics, Sample(
        iteration=iteration,
        order=order,
        condition=condition,
        elapsed_ns=elapsed_ns,
        trace_event_count=trace_count,
        trace_jsonl_bytes=trace_bytes,
    )


def _prepare_run(
    config: BenchmarkConfig,
    *,
    sample_root: Path,
    condition: Literal["off", "on", "failure"],
) -> _PreparedRun:
    workspace = sample_root / "workspace"
    workspace.mkdir(parents=True, exist_ok=True)
    store = JsonlSessionStore(sample_root / "data")
    session_id = f"insights_{condition}_{sample_root.name}"
    tool_results: list[ToolResult] = []

    def write_artifact(*, content: str) -> ToolResult:
        if config.tool_delay_ms:
            time.sleep(config.tool_delay_ms / 1000.0)
        (workspace / "artifact.txt").write_text(content, encoding="utf-8")
        result = ToolResult(
            name="benchmark_write",
            ok=True,
            content="wrote artifact.txt",
            data={"path": "artifact.txt", "bytes": len(content.encode("utf-8"))},
        )
        tool_results.append(result)
        return result

    tool = Tool(
        ToolDefinition(
            name="benchmark_write",
            description="Write the deterministic local benchmark artifact.",
            parameters={
                "type": "object",
                "properties": {"content": {"type": "string"}},
                "required": ["content"],
            },
        ),
        write_artifact,
    )
    session = AgentSession.from_project(
        store=store,
        session_id=session_id,
        project_root=workspace,
        tools=[tool],
    )
    warnings: list[str] = []
    trace_factory = None
    if condition == "on":
        trace_factory = lambda current: SafeTraceRecorder(
            TraceRecorder(store=current.store, session_id=current.session_id),
            warning_callback=warnings.append,
        )
    elif condition == "failure":
        trace_factory = lambda _current: SafeTraceRecorder(
            _FailingRecorder(),  # type: ignore[arg-type]
            warning_callback=warnings.append,
        )
    provider = _SyntheticProvider(config.provider_delay_ms)
    runner = AgentChatRunner(
        current_session=CurrentSessionState(session),
        provider=provider,
        tools=[tool],
        trace_recorder_factory=trace_factory,
    )
    return _PreparedRun(
        runner=runner,
        provider=provider,
        store=store,
        session_id=session_id,
        workspace=workspace,
        tool_results=tool_results,
        warnings=warnings,
    )


def _semantic_signature(
    prepared: _PreparedRun,
    response: ChatResponse,
) -> dict[str, Any]:
    artifact = (prepared.workspace / "artifact.txt").read_text(encoding="utf-8")
    view = prepared.store.rebuild_session_view(prepared.session_id)
    transcript = [
        {
            "role": message.role,
            "parts": [
                {
                    "kind": part.kind,
                    "content": part.content,
                    "tool_name": part.metadata.get("tool_name"),
                    "ok": part.metadata.get("ok"),
                }
                for part in message.parts
            ],
        }
        for message in view.messages
    ]
    return {
        "response": {
            "provider": response.provider,
            "model": response.model,
            "content": response.content,
            "finish_reason": response.finish_reason,
            "tool_calls": len(response.tool_calls),
        },
        "tool_results": [asdict(result) for result in prepared.tool_results],
        "final_artifact": artifact,
        "provider_call_count": len(prepared.provider.requests),
        "transcript": transcript,
    }


def _trace_storage_metrics(
    store: JsonlSessionStore,
    session_id: str,
) -> tuple[int, int]:
    path = store.sessions_dir / f"{session_id}.jsonl"
    count = 0
    byte_count = 0
    for raw_line in path.read_bytes().splitlines(keepends=True):
        data = json.loads(raw_line.decode("utf-8"))
        if str(data.get("type", "")).startswith("trace_"):
            count += 1
            byte_count += len(raw_line)
    return count, byte_count


def _run_failure_degradation_check(
    config: BenchmarkConfig,
    *,
    root: Path,
) -> tuple[dict[str, Any], int]:
    prepared = _prepare_run(
        config,
        sample_root=root / "failure-degradation",
        condition="failure",
    )
    response = prepared.runner.run_user_turn("create the deterministic benchmark artifact")
    trace_count, trace_bytes = _trace_storage_metrics(prepared.store, prepared.session_id)
    if trace_count != 0 or trace_bytes != 0:
        raise AssertionError("failed facade unexpectedly persisted trace data")
    return _semantic_signature(prepared, response), len(prepared.warnings)


def _positive_int(value: str) -> int:
    parsed = int(value)
    if parsed < 1:
        raise argparse.ArgumentTypeError("must be at least 1")
    return parsed


def _non_negative_int(value: str) -> int:
    parsed = int(value)
    if parsed < 0:
        raise argparse.ArgumentTypeError("must be non-negative")
    return parsed


def _non_negative_float(value: str) -> float:
    parsed = float(value)
    if not math.isfinite(parsed) or parsed < 0:
        raise argparse.ArgumentTypeError("must be a finite non-negative number")
    return parsed


def build_parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--iterations", type=_positive_int, default=20)
    parser.add_argument("--warmup", type=_non_negative_int, default=3)
    parser.add_argument("--provider-delay-ms", type=_non_negative_float, default=100.0)
    parser.add_argument("--tool-delay-ms", type=_non_negative_float, default=25.0)
    parser.add_argument("--output", default=DEFAULT_OUTPUT)
    parser.add_argument(
        "--max-overhead-percent",
        type=_non_negative_float,
        help="Optional environment-specific gate; omitted by default.",
    )
    return parser


def main(argv: list[str] | None = None) -> int:
    args = build_parser().parse_args(argv)
    config = BenchmarkConfig(
        iterations=args.iterations,
        warmup=args.warmup,
        provider_delay_ms=args.provider_delay_ms,
        tool_delay_ms=args.tool_delay_ms,
        max_overhead_percent=args.max_overhead_percent,
    )
    with tempfile.TemporaryDirectory(prefix="firstcoder-insights-ab-") as temporary:
        report = run_benchmark(config, work_root=temporary)
    write_report(args.output, report)
    print(json.dumps(report, ensure_ascii=False, indent=2, sort_keys=True))
    return 0 if report["gate"]["passed"] else 2


if __name__ == "__main__":
    raise SystemExit(main())
