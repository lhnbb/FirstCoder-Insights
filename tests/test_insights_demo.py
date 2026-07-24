from __future__ import annotations

import socket
from pathlib import Path

import pytest

from benchmark.insights.demo import DEMO_ANSWER, run_demo
from firstcoder.cli import main as cli_main
from firstcoder.context.store import JsonlSessionStore
from firstcoder.insights.reader import TraceReader


def test_offline_demo_uses_real_agent_trace_and_cli_without_network(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
    capsys: pytest.CaptureFixture[str],
) -> None:
    def deny_network(*_args, **_kwargs):
        raise AssertionError("offline Insights demo attempted network access")

    monkeypatch.setattr(socket, "getaddrinfo", deny_network)
    monkeypatch.setattr(socket, "create_connection", deny_network)
    monkeypatch.setattr(socket.socket, "connect", deny_network)
    data_root = tmp_path / "demo-data"

    result = run_demo(data_root=data_root, session_id="demo-test")

    assert result.answer == DEMO_ANSWER
    assert result.provider_calls == 2
    assert [item.content for item in result.tool_results] == ["19 + 23 = 42"]

    runs = TraceReader(store=JsonlSessionStore(data_root)).list_runs("demo-test")
    assert len(runs) == 1
    run = runs[0]
    assert run.run_id == result.run_id
    assert run.status == "success"
    assert run.is_complete
    assert [span.kind for span in run.spans].count("provider") == 2
    assert [span.kind for span in run.spans].count("tool") == 1
    assert all(span.is_complete and span.status == "success" for span in run.spans)

    location = ["--data-root", str(data_root), "--session-id", "demo-test"]
    assert cli_main(["trace", "list", *location]) == 0
    assert result.run_id in capsys.readouterr().out
    assert cli_main(["trace", "show", result.run_id, *location]) == 0
    shown = capsys.readouterr().out
    assert "Provider calls: 2" in shown
    assert "Tool calls: 1" in shown

    export_path = tmp_path / "report.md"
    assert (
        cli_main(
            [
                "trace",
                "export",
                result.run_id,
                "--format",
                "markdown",
                "--output",
                str(export_path),
                *location,
            ]
        )
        == 0
    )
    assert result.run_id in export_path.read_text(encoding="utf-8")


def test_demo_trace_does_not_change_business_result(tmp_path: Path) -> None:
    traced = run_demo(data_root=tmp_path / "traced", session_id="demo-traced")
    untraced = run_demo(
        data_root=tmp_path / "untraced",
        session_id="demo-untraced",
        insights_enabled=False,
    )

    assert traced.answer == untraced.answer == DEMO_ANSWER
    assert traced.tool_results == untraced.tool_results
    assert traced.provider_calls == untraced.provider_calls == 2
    assert untraced.run_id == ""


def test_demo_refuses_implicit_session_reuse(tmp_path: Path) -> None:
    data_root = tmp_path / "demo-data"
    first = run_demo(data_root=data_root, session_id="stable-demo")

    with pytest.raises(FileExistsError, match="--reuse-session"):
        run_demo(data_root=data_root, session_id="stable-demo")

    second = run_demo(
        data_root=data_root,
        session_id="stable-demo",
        reuse_session=True,
    )
    assert second.run_id != first.run_id
    assert len(TraceReader(store=JsonlSessionStore(data_root)).list_runs("stable-demo")) == 2
