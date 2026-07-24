"""Isolate JSONL append and SessionIndex maintenance costs."""

from __future__ import annotations

import argparse
import json
import platform
import statistics
import sys
import tempfile
import time
from dataclasses import dataclass
from pathlib import Path
from typing import Callable

PROJECT_ROOT = Path(__file__).resolve().parents[2]
if str(PROJECT_ROOT) not in sys.path:
    sys.path.insert(0, str(PROJECT_ROOT))

from firstcoder.context.events import SessionEvent
from firstcoder.context.store import JsonlSessionStore
from firstcoder.session.index import SessionIndex


EVENTS_PER_RUN = 8


@dataclass(frozen=True, slots=True)
class Measurement:
    operation: str
    trial: int
    event_samples_ns: list[int]

    @property
    def run_ns(self) -> int:
        return sum(self.event_samples_ns)


def run_microbenchmark(*, iterations: int, work_root: str | Path) -> dict:
    if iterations < 1:
        raise ValueError("iterations must be at least 1")
    root = Path(work_root)
    root.mkdir(parents=True, exist_ok=True)
    measurements: list[Measurement] = []
    operations: tuple[tuple[str, Callable[[JsonlSessionStore, SessionEvent], None]], ...] = (
        ("append_event_with_index", _append_with_index),
        ("jsonl_append_only", _append_jsonl_only),
        ("session_index_update_only", _update_index_only),
    )
    for trial in range(iterations):
        ordered = operations if trial % 2 == 0 else tuple(reversed(operations))
        for operation, execute in ordered:
            store, events = _prepare_trial(root / f"{trial:04d}-{operation}")
            samples: list[int] = []
            for event in events:
                if operation == "session_index_update_only":
                    _append_jsonl_only(store, event)
                started = time.perf_counter_ns()
                execute(store, event)
                samples.append(time.perf_counter_ns() - started)
            measurements.append(Measurement(operation, trial, samples))

    summaries = {}
    for operation, _execute in operations:
        selected = [item for item in measurements if item.operation == operation]
        per_event = [value for item in selected for value in item.event_samples_ns]
        per_run = [item.run_ns for item in selected]
        summaries[operation] = {
            "median_per_event_ns": float(statistics.median(per_event)),
            "median_per_event_ms": statistics.median(per_event) / 1_000_000.0,
            "median_per_run_ns": float(statistics.median(per_run)),
            "median_per_run_ms": statistics.median(per_run) / 1_000_000.0,
            "raw_run_ns": per_run,
        }
    full = summaries["append_event_with_index"]["median_per_run_ns"]
    jsonl = summaries["jsonl_append_only"]["median_per_run_ns"]
    index = summaries["session_index_update_only"]["median_per_run_ns"]
    return {
        "schema_version": 1,
        "benchmark": "firstcoder_insights_storage_isolation",
        "iterations": iterations,
        "events_per_run": EVENTS_PER_RUN,
        "clock": "perf_counter_ns",
        "environment": {
            "python": platform.python_version(),
            "platform": platform.platform(),
            "processor": platform.processor(),
        },
        "summary": summaries,
        "derived": {
            "full_minus_jsonl_median_run_ns": full - jsonl,
            "index_share_of_full_percent": index / full * 100.0 if full else None,
        },
    }


def _prepare_trial(path: Path) -> tuple[JsonlSessionStore, list[SessionEvent]]:
    store = JsonlSessionStore(path)
    session_id = "microbench"
    _append_jsonl_only(
        store,
        SessionEvent(
            id="seed",
            session_id=session_id,
            type="session_created",
            payload={"title": "Storage microbenchmark"},
            created_at="2026-07-23T00:00:00Z",
        ),
    )
    SessionIndex(store.root).update_event(
        SessionEvent(
            id="seed",
            session_id=session_id,
            type="session_created",
            payload={"title": "Storage microbenchmark"},
            created_at="2026-07-23T00:00:00Z",
        )
    )
    events = [
        SessionEvent(
            id=f"trace-{index}",
            session_id=session_id,
            type=(
                "trace_run_started"
                if index == 0
                else "trace_run_completed"
                if index == EVENTS_PER_RUN - 1
                else "trace_span_started"
                if index % 2
                else "trace_span_completed"
            ),
            payload={
                "schema_version": 1,
                "run_id": "run_microbench",
                "span_id": f"span-{index // 2}" if 0 < index < 7 else None,
                "kind": "provider",
                "name": "complete",
                "attributes": {"provider": "fake", "model": "local", "mode": "sync"},
                "metrics": {"input_tokens": 10, "output_tokens": 5, "total_tokens": 15},
                "started_at": "2026-07-23T00:00:01Z",
                "ended_at": "2026-07-23T00:00:02Z",
                "duration_ms": 1.0,
                "status": "success",
            },
            created_at=f"2026-07-23T00:00:{index + 1:02d}Z",
        )
        for index in range(EVENTS_PER_RUN)
    ]
    return store, events


def _append_with_index(store: JsonlSessionStore, event: SessionEvent) -> None:
    store.append_event(event)


def _append_jsonl_only(store: JsonlSessionStore, event: SessionEvent) -> None:
    path = store.sessions_dir / f"{event.session_id}.jsonl"
    with path.open("a", encoding="utf-8") as file:
        file.write(json.dumps(event.to_dict(), ensure_ascii=False, sort_keys=True))
        file.write("\n")


def _update_index_only(store: JsonlSessionStore, event: SessionEvent) -> None:
    SessionIndex(store.root).update_event(event)


def build_parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--iterations", type=int, default=20)
    parser.add_argument("--output")
    return parser


def main(argv: list[str] | None = None) -> int:
    args = build_parser().parse_args(argv)
    with tempfile.TemporaryDirectory(prefix="firstcoder-insights-storage-") as temporary:
        report = run_microbenchmark(iterations=args.iterations, work_root=temporary)
    text = json.dumps(report, ensure_ascii=False, indent=2, sort_keys=True) + "\n"
    if args.output:
        destination = Path(args.output)
        destination.parent.mkdir(parents=True, exist_ok=True)
        destination.write_text(text, encoding="utf-8")
    print(text, end="")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
