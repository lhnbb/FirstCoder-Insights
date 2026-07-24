import json
from pathlib import Path

import pytest

from benchmark.insights.runner import (
    BenchmarkConfig,
    Sample,
    build_parser,
    calculate_statistics,
    run_benchmark,
    summarize_samples,
    write_report,
)
from benchmark.insights.storage_microbench import run_microbenchmark


def test_parser_validates_numeric_arguments() -> None:
    parser = build_parser()
    args = parser.parse_args(
        [
            "--iterations",
            "2",
            "--warmup",
            "0",
            "--provider-delay-ms",
            "1.5",
            "--tool-delay-ms",
            "0",
            "--max-overhead-percent",
            "3",
        ]
    )

    assert args.iterations == 2
    assert args.warmup == 0
    assert args.provider_delay_ms == 1.5
    assert args.max_overhead_percent == 3.0
    with pytest.raises(SystemExit):
        parser.parse_args(["--iterations", "0"])
    with pytest.raises(SystemExit):
        parser.parse_args(["--tool-delay-ms", "-1"])


def test_statistics_use_median_and_nearest_rank_p95() -> None:
    assert calculate_statistics(list(range(1, 21))) == {
        "median_ns": 10.5,
        "p95_ns": 19.0,
    }
    samples = [
        Sample(0, 0, "off", 100, 0, 0),
        Sample(0, 1, "on", 125, 8, 4000),
        Sample(1, 1, "off", 110, 0, 0),
        Sample(1, 0, "on", 135, 8, 4200),
    ]

    summary = summarize_samples(samples)

    assert summary["absolute_overhead_ns"] == 25.0
    assert summary["percent_overhead"] == pytest.approx(23.8095238)
    assert summary["conditions"]["on"]["trace_event_count_per_run"] == 8
    assert summary["conditions"]["on"]["trace_jsonl_bytes_per_run"] == 4100


def test_report_is_utf8_json_with_stable_top_level_schema(tmp_path: Path) -> None:
    report = {
        "schema_version": 1,
        "benchmark": "firstcoder_insights_trace_ab",
        "config": {},
        "measurement": {},
        "environment": {"note": "本地"},
        "raw_samples": [],
        "summary": {},
        "semantics": {},
        "failure_degradation": {},
        "gate": {},
    }
    output = tmp_path / "report.json"

    write_report(output, report)

    raw = output.read_bytes()
    assert "本地".encode() in raw
    loaded = json.loads(raw.decode("utf-8"))
    assert set(loaded) == {
        "schema_version",
        "benchmark",
        "config",
        "measurement",
        "environment",
        "raw_samples",
        "summary",
        "semantics",
        "failure_degradation",
        "gate",
    }


def test_minimal_smoke_run_exercises_run_provider_tool_and_degradation(
    tmp_path: Path,
) -> None:
    report = run_benchmark(
        BenchmarkConfig(
            iterations=1,
            warmup=0,
            provider_delay_ms=0,
            tool_delay_ms=0,
        ),
        work_root=tmp_path,
    )

    assert [sample["condition"] for sample in report["raw_samples"]] == ["off", "on"]
    assert report["summary"]["conditions"]["off"]["trace_event_count_per_run"] == 0
    assert report["summary"]["conditions"]["on"]["trace_event_count_per_run"] == 8
    assert report["summary"]["conditions"]["on"]["trace_jsonl_bytes_per_run"] > 0
    assert report["semantics"]["measured_off_on_match"] is True
    assert report["semantics"]["provider_calls_per_run"] == 2
    assert report["semantics"]["tool_executions_per_run"] == 1
    assert report["failure_degradation"]["business_semantics_match"] is True
    assert report["failure_degradation"]["warning_count"] == 1
    assert report["gate"] == {
        "configured": False,
        "max_overhead_percent": None,
        "passed": True,
    }


def test_storage_microbenchmark_reports_all_isolated_paths(tmp_path: Path) -> None:
    report = run_microbenchmark(iterations=1, work_root=tmp_path)

    assert report["events_per_run"] == 8
    assert set(report["summary"]) == {
        "append_event_with_index",
        "jsonl_append_only",
        "session_index_update_only",
    }
    for summary in report["summary"].values():
        assert summary["median_per_event_ns"] > 0
        assert summary["median_per_run_ns"] > 0
        assert len(summary["raw_run_ns"]) == 1
