import json
from pathlib import Path

from dataclasses import dataclass, field

import firstcoder.cli as cli
from firstcoder.cli import CliConfig, main, read_message, run_repl
from firstcoder.config.settings import AppConfig
from firstcoder.context.events import SessionEvent
from firstcoder.context.store import JsonlSessionStore


@dataclass
class FakeResponse:
    content: str
    finish_reason: str = "stop"


@dataclass
class FakePending:
    id: str
    kind: str
    question: str
    options: list[object] = field(default_factory=list)


@dataclass
class FakeOption:
    id: str
    label: str


@dataclass
class FakeChatRunner:
    replies: list[FakeResponse]
    pending_after_turn: FakePending | None = None
    pending_after_resume: list[FakePending | None] | None = None
    turns: list[str] = field(default_factory=list)
    resumes: list[tuple[str, str]] = field(default_factory=list)
    last_pending_input: FakePending | None = None

    def run_user_turn(self, content: str) -> FakeResponse:
        self.turns.append(content)
        self.last_pending_input = self.pending_after_turn
        return self.replies.pop(0)

    def resume_with_user_input(self, request_id: str, answer: str) -> FakeResponse:
        self.resumes.append((request_id, answer))
        if self.pending_after_resume is None:
            self.last_pending_input = None
        else:
            self.last_pending_input = self.pending_after_resume.pop(0)
        return self.replies.pop(0)


class FakeCliApp:
    def __init__(self) -> None:
        self.run_count = 0

    def run(self) -> None:
        self.run_count += 1


def test_read_message_prefers_argument_over_stdin():
    assert read_message("hello", stdin_text="ignored") == "hello"


def test_read_message_reads_stdin_when_message_missing():
    assert read_message(None, stdin_text="hello from stdin\n") == "hello from stdin"


def test_main_runs_single_message_with_injected_runner(tmp_path: Path, capsys):
    seen: list[CliConfig] = []

    def fake_runner(config: CliConfig) -> str:
        seen.append(config)
        return "done"

    exit_code = main(
        [
            "--project",
            str(tmp_path),
            "--data-root",
            str(tmp_path / ".fc"),
            "--session-id",
            "cli_test",
            "--message",
            "solve it",
            "--insights",
        ],
        runner=fake_runner,
    )

    assert exit_code == 0
    assert capsys.readouterr().out == "done\n"
    assert seen == [
        CliConfig(
            project_root=tmp_path,
            data_root=tmp_path / ".fc",
            session_id="cli_test",
            provider_name=None,
            message="solve it",
            max_tool_rounds=None,
            benchmark=False,
            insights=True,
        )
    ]


def test_main_returns_error_for_empty_message(tmp_path: Path, capsys):
    exit_code = main(["--project", str(tmp_path)], stdin_text="")

    assert exit_code == 2
    assert "message is required" in capsys.readouterr().err


def test_main_config_path_prints_global_and_project_paths(tmp_path: Path, monkeypatch, capsys):
    monkeypatch.setenv("XDG_CONFIG_HOME", str(tmp_path / "xdg"))

    exit_code = main(["--project", str(tmp_path), "config", "path"])

    output = capsys.readouterr().out
    assert exit_code == 0
    assert f"global: {tmp_path / 'xdg' / 'firstcoder' / 'config.toml'}" in output
    assert f"project: {tmp_path / 'firstcoder.toml'}" in output


def test_main_config_init_creates_global_config(tmp_path: Path, monkeypatch, capsys):
    monkeypatch.setenv("XDG_CONFIG_HOME", str(tmp_path / "xdg"))

    exit_code = main(["config", "init"])

    config_path = tmp_path / "xdg" / "firstcoder" / "config.toml"
    assert exit_code == 0
    assert config_path.exists()
    assert "api_key_env" in config_path.read_text(encoding="utf-8")
    assert f"created: {config_path}" in capsys.readouterr().out


def test_main_mcp_add_remote_accepts_bearer_token_environment_variable(tmp_path: Path, monkeypatch, capsys):
    monkeypatch.setenv("XDG_CONFIG_HOME", str(tmp_path / "xdg"))

    exit_code = main(
        [
            "mcp",
            "add",
            "github",
            "--url",
            "https://example.test/mcp",
            "--bearer-token-env-var",
            "GITHUB_PAT_TOKEN",
        ]
    )

    config = (tmp_path / "xdg" / "firstcoder" / "config.toml").read_text(encoding="utf-8")
    assert exit_code == 0
    assert 'bearer_token_env_var = "GITHUB_PAT_TOKEN"' in config
    assert "Added remote MCP server: github" in capsys.readouterr().out


def test_main_config_init_refuses_to_overwrite_without_force(tmp_path: Path, monkeypatch, capsys):
    monkeypatch.setenv("XDG_CONFIG_HOME", str(tmp_path / "xdg"))
    config_path = tmp_path / "xdg" / "firstcoder" / "config.toml"
    config_path.parent.mkdir(parents=True)
    config_path.write_text("existing", encoding="utf-8")

    exit_code = main(["config", "init"])

    assert exit_code == 1
    assert config_path.read_text(encoding="utf-8") == "existing"
    assert "already exists" in capsys.readouterr().err


def test_main_config_show_uses_project_config_without_leaking_key(tmp_path: Path, monkeypatch, capsys):
    monkeypatch.delenv("FIRSTCODER_PROVIDER", raising=False)
    monkeypatch.setenv("YURENAPI_API_KEY", "secret-key")
    (tmp_path / "firstcoder.toml").write_text(
        "\n".join(
            [
                'model = "yurenapi/gpt-5.5"',
                "[provider]",
                'type = "openai-compatible"',
                'name = "yurenapi"',
                'base_url = "https://yurenapi.cn/v1"',
                'api_key_env = "YURENAPI_API_KEY"',
                "parallel_tool_calls = true",
            ]
        ),
        encoding="utf-8",
    )

    exit_code = main(["--project", str(tmp_path), "config", "show"])

    output = capsys.readouterr().out
    assert exit_code == 0
    assert "provider: openai-compatible" in output
    assert "model: yurenapi/gpt-5.5" in output
    assert "base_url: https://yurenapi.cn/v1" in output
    assert "parallel_tool_calls: true" in output
    assert "insights: disabled" in output
    assert "secret-key" not in output


def test_main_tui_runs_textual_app(monkeypatch, tmp_path: Path):
    app = FakeCliApp()
    seen: list[CliConfig] = []

    def fake_create_cli_app(config: CliConfig):
        seen.append(config)
        return app

    monkeypatch.setattr(cli, "create_cli_app", fake_create_cli_app)

    exit_code = main(
        [
            "--project",
            str(tmp_path),
            "--data-root",
            str(tmp_path / ".fc"),
            "--session-id",
            "tui_test",
            "--tui",
            "--insights",
            "--max-tool-rounds",
            "3",
        ]
    )

    assert exit_code == 0
    assert app.run_count == 1
    assert seen == [
        CliConfig(
            project_root=tmp_path,
            data_root=tmp_path / ".fc",
            session_id="tui_test",
            provider_name=None,
            message="",
            max_tool_rounds=3,
            benchmark=False,
            insights=True,
        )
    ]


def test_main_interactive_passes_insights_to_app_creation(monkeypatch, tmp_path: Path):
    seen: list[CliConfig] = []
    chat_runner = FakeChatRunner(replies=[])

    def fake_create_cli_app(config: CliConfig):
        seen.append(config)
        return type("InteractiveApp", (), {"chat_runner": chat_runner})()

    monkeypatch.setattr(cli, "create_cli_app", fake_create_cli_app)

    exit_code = main(
        ["--project", str(tmp_path), "--interactive", "--insights"],
        stdin_text="/exit\n",
    )

    assert exit_code == 0
    assert seen[0].insights is True


def test_create_cli_app_resolves_cli_and_config_insights_priority(monkeypatch, tmp_path: Path):
    created: list[dict[str, object]] = []

    def fake_create_firstcoder_app(**kwargs):
        created.append(kwargs)
        return object()

    monkeypatch.setattr(cli, "create_firstcoder_app", fake_create_firstcoder_app)
    monkeypatch.setattr(
        cli,
        "load_config",
        lambda *_args, **_kwargs: AppConfig(
            provider_name="openai",
            env={},
            global_config={"insights": {"enabled": True}},
        ),
    )

    cli.create_cli_app(
        CliConfig(
            project_root=tmp_path,
            data_root=None,
            session_id=None,
            provider_name=None,
            message="",
        )
    )
    assert created[-1]["insights_enabled"] is False
    assert created[-1]["app_config"].insights_enabled() is True

    monkeypatch.setattr(
        cli,
        "load_config",
        lambda *_args, **_kwargs: AppConfig(provider_name="openai", env={}),
    )
    cli.create_cli_app(
        CliConfig(
            project_root=tmp_path,
            data_root=None,
            session_id=None,
            provider_name=None,
            message="",
            insights=True,
        )
    )
    assert created[-1]["insights_enabled"] is True

    cli.create_cli_app(
        CliConfig(
            project_root=tmp_path,
            data_root=None,
            session_id=None,
            provider_name=None,
            message="",
        )
    )
    assert created[-1]["insights_enabled"] is False


def test_run_repl_sends_multiple_user_messages(capsys):
    runner = FakeChatRunner(
        replies=[
            FakeResponse("first reply"),
            FakeResponse("second reply"),
        ]
    )

    run_repl(runner, ["hello", "continue"])

    assert runner.turns == ["hello", "continue"]
    assert capsys.readouterr().out == "FirstCoder> first reply\nFirstCoder> second reply\n"


def test_run_repl_routes_next_line_to_pending_permission(capsys):
    runner = FakeChatRunner(
        replies=[
            FakeResponse("need permission", finish_reason="waiting_for_user_input"),
            FakeResponse("done"),
        ],
        pending_after_turn=FakePending(id="perm_1", kind="permission_confirmation", question="Allow?"),
    )

    run_repl(runner, ["write file", "allow_once"])

    assert runner.turns == ["write file"]
    assert runner.resumes == [("perm_1", "allow_once")]
    assert capsys.readouterr().out == (
        "FirstCoder> need permission\n"
        "Permission> Allow?\n"
        "Choose:\n"
        "  1. Deny\n"
        "  2. Allow once\n"
        "  3. Allow always for same scope\n"
        "FirstCoder> done\n"
    )


def test_run_repl_accepts_human_permission_aliases(capsys):
    runner = FakeChatRunner(
        replies=[
            FakeResponse("need permission", finish_reason="waiting_for_user_input"),
            FakeResponse("done"),
        ],
        pending_after_turn=FakePending(id="perm_1", kind="permission_confirmation", question="Allow?"),
    )

    run_repl(runner, ["write file", "always"])

    assert runner.resumes == [("perm_1", "allow_always_same_scope")]
    assert "3. Allow always for same scope" in capsys.readouterr().out


def test_run_repl_accepts_permission_rejection_feedback(capsys):
    runner = FakeChatRunner(
        replies=[
            FakeResponse("need permission", finish_reason="waiting_for_user_input"),
            FakeResponse("done"),
        ],
        pending_after_turn=FakePending(id="perm_1", kind="permission_confirmation", question="Allow?"),
    )

    run_repl(runner, ["write file", "reject: keep the title"])

    assert runner.resumes == [("perm_1", "reject_with_feedback: keep the title")]


def test_run_repl_renders_and_accepts_pending_permission_options(capsys):
    runner = FakeChatRunner(
        replies=[
            FakeResponse("need permission", finish_reason="waiting_for_user_input"),
            FakeResponse("done"),
        ],
        pending_after_turn=FakePending(
            id="perm_1",
            kind="permission_confirmation",
            question="Allow?",
            options=[
                FakeOption(id="deny", label="Deny"),
                FakeOption(id="allow_once", label="Allow once"),
                FakeOption(id="allow_always_same_scope", label="Allow always"),
            ],
        ),
    )

    run_repl(runner, ["write file", "Allow always"])

    assert runner.resumes == [("perm_1", "allow_always_same_scope")]
    output = capsys.readouterr().out
    assert "3. Allow always (allow_always_same_scope)" in output


def test_run_repl_reprompts_unknown_permission_choice(capsys):
    runner = FakeChatRunner(
        replies=[
            FakeResponse("need permission", finish_reason="waiting_for_user_input"),
            FakeResponse("done"),
        ],
        pending_after_turn=FakePending(id="perm_1", kind="permission_confirmation", question="Allow?"),
    )

    run_repl(runner, ["write file", "maybe", "2"])

    assert runner.resumes == [("perm_1", "allow_once")]
    output = capsys.readouterr().out
    assert "Unknown permission choice: maybe" in output
    assert "Please choose 1, 2, 3." in output


def test_run_repl_auto_approves_repeated_permissions(capsys):
    runner = FakeChatRunner(
        replies=[
            FakeResponse("need first", finish_reason="waiting_for_user_input"),
            FakeResponse("need second", finish_reason="waiting_for_user_input"),
            FakeResponse("done"),
        ],
        pending_after_turn=FakePending(id="perm_1", kind="permission_confirmation", question="Allow first?"),
        pending_after_resume=[FakePending(id="perm_2", kind="permission_confirmation", question="Allow second?"), None],
    )

    run_repl(runner, ["work"], auto_approve=True)

    assert runner.turns == ["work"]
    assert runner.resumes == [("perm_1", "allow_once"), ("perm_2", "allow_once")]
    assert "Auto-approve> allow_once" in capsys.readouterr().out


def test_main_parses_max_tool_rounds_for_single_message(tmp_path: Path):
    seen: list[CliConfig] = []

    def fake_runner(config: CliConfig) -> str:
        seen.append(config)
        return "done"

    exit_code = main(
        [
            "--project",
            str(tmp_path),
            "--message",
            "solve it",
            "--max-tool-rounds",
            "80",
        ],
        runner=fake_runner,
    )

    assert exit_code == 0
    assert seen[0].max_tool_rounds == 80


def test_main_parses_benchmark_mode_for_single_message(tmp_path: Path):
    seen: list[CliConfig] = []

    def fake_runner(config: CliConfig) -> str:
        seen.append(config)
        return "done"

    exit_code = main(
        [
            "--project",
            str(tmp_path),
            "--data-root",
            str(tmp_path / ".fc-bench"),
            "--session-id",
            "terminal_task",
            "--message",
            "solve it",
            "--benchmark",
            "--max-tool-rounds",
            "120",
        ],
        runner=fake_runner,
    )

    assert exit_code == 0
    assert seen == [
        CliConfig(
            project_root=tmp_path,
            data_root=tmp_path / ".fc-bench",
            session_id="terminal_task",
            provider_name=None,
            message="solve it",
            max_tool_rounds=120,
            benchmark=True,
        )
    ]


def test_mcp_add_list_and_remove_manage_global_configuration(tmp_path: Path, monkeypatch, capsys) -> None:
    monkeypatch.setenv("XDG_CONFIG_HOME", str(tmp_path / "xdg"))

    assert main(["mcp", "add", "everything", "npx", "-y", "@modelcontextprotocol/server-everything"]) == 0
    assert main(["mcp", "add", "parallel", "--url", "https://search.parallel.ai/mcp"]) == 0
    assert main(["mcp", "list"]) == 0

    output = capsys.readouterr().out
    assert "Added local MCP server: everything" in output
    assert "Added remote MCP server: parallel" in output
    assert "everything local npx -y @modelcontextprotocol/server-everything enabled" in output
    assert "parallel remote https://search.parallel.ai/mcp enabled" in output

    assert main(["mcp", "remove", "everything"]) == 0
    assert "Removed MCP server: everything" in capsys.readouterr().out


def test_mcp_add_validates_remote_and_key_value_options(tmp_path: Path, monkeypatch, capsys) -> None:
    monkeypatch.setenv("XDG_CONFIG_HOME", str(tmp_path / "xdg"))

    assert main(["mcp", "add", "remote", "--url", "https://example.test/mcp", "--env", "KEY=VALUE"]) == 2
    assert "--env is only supported" in capsys.readouterr().err
    assert main(["mcp", "add", "remote", "--url", "https://example.test/mcp", "--header", "broken"]) == 2
    assert "KEY=VALUE" in capsys.readouterr().err


def test_trace_list_is_stably_sorted_and_shows_summary_fields(tmp_path: Path, capsys) -> None:
    data_root = tmp_path / "data"
    _write_trace_session(
        data_root,
        "sess_trace",
        [
            _trace_event(
                "1",
                "trace_run_started",
                {"run_id": "run_z", "name": "later", "started_at": "2026-07-24T02:00:00Z"},
            ),
            _trace_event(
                "2",
                "trace_run_completed",
                {
                    "run_id": "run_z",
                    "name": "later",
                    "status": "success",
                    "ended_at": "2026-07-24T02:00:01Z",
                    "duration_ms": 1000,
                },
            ),
            _trace_event(
                "3",
                "trace_run_started",
                {"run_id": "run_b", "name": "同一时刻 B", "started_at": "2026-07-24T01:00:00Z"},
            ),
            _trace_event(
                "4",
                "trace_run_started",
                {"run_id": "run_a", "name": "same A", "started_at": "2026-07-24T01:00:00Z"},
            ),
        ],
    )

    exit_code = main(
        [
            "trace",
            "list",
            "--project",
            str(tmp_path),
            "--data-root",
            str(data_root),
            "--session-id",
            "sess_trace",
        ]
    )

    lines = capsys.readouterr().out.splitlines()
    assert exit_code == 0
    assert lines[0] == "RUN ID\tSTATUS\tCOMPLETE\tDURATION\tSTARTED\tNAME"
    assert [line.split("\t", 1)[0] for line in lines[1:]] == ["run_a", "run_b", "run_z"]
    assert lines[-1] == "run_z\tsuccess\tyes\t1000 ms\t2026-07-24T02:00:00Z\tlater"


def test_trace_list_empty_session_is_success_and_does_not_change_session(tmp_path: Path, capsys) -> None:
    data_root = tmp_path / ".firstcoder"
    session_path = data_root / "sessions" / "sess_empty.jsonl"
    session_path.parent.mkdir(parents=True)
    session_path.write_text("", encoding="utf-8")
    before = session_path.stat().st_mtime_ns

    exit_code = main(["trace", "list", "--project", str(tmp_path), "--session-id", "sess_empty"])

    assert exit_code == 0
    assert capsys.readouterr().out == "No trace runs found for session: sess_empty\n"
    assert session_path.stat().st_mtime_ns == before
    assert not (data_root / "session_index.json").exists()


def test_trace_show_uses_existing_text_renderer(tmp_path: Path, capsys) -> None:
    data_root = tmp_path / "data"
    _write_trace_session(
        data_root,
        "sess_show",
        [
            _trace_event(
                "1",
                "trace_run_started",
                {"run_id": "run_show", "name": "demo", "started_at": "2026-07-24T01:00:00Z"},
            ),
            _trace_event(
                "2",
                "trace_run_completed",
                {
                    "run_id": "run_show",
                    "status": "success",
                    "ended_at": "2026-07-24T01:00:00.250Z",
                    "duration_ms": 250,
                },
            ),
        ],
    )

    exit_code = main(
        [
            "--data-root",
            str(data_root),
            "--session-id",
            "sess_show",
            "trace",
            "show",
            "run_show",
        ]
    )

    output = capsys.readouterr().out
    assert exit_code == 0
    assert "FirstCoder Insights: demo" in output
    assert "Run: run_show" in output
    assert "Duration: 250 ms" in output


def test_trace_export_json_is_utf8_parseable_and_markdown_uses_renderer(
    tmp_path: Path,
    capsys,
) -> None:
    data_root = tmp_path / "data"
    _write_trace_session(
        data_root,
        "sess_export",
        [
            _trace_event(
                "1",
                "trace_run_started",
                {"run_id": "run_export", "name": "中文演示", "started_at": "2026-07-24T01:00:00Z"},
            )
        ],
    )
    json_path = tmp_path / "exports" / "trace.json"
    markdown_path = tmp_path / "exports" / "trace.md"

    assert (
        main(
            [
                "trace",
                "export",
                "run_export",
                "--format",
                "json",
                "--output",
                str(json_path),
                "--data-root",
                str(data_root),
                "--session-id",
                "sess_export",
            ]
        )
        == 0
    )
    assert (
        main(
            [
                "trace",
                "export",
                "run_export",
                "--format",
                "markdown",
                "--output",
                str(markdown_path),
                "--data-root",
                str(data_root),
                "--session-id",
                "sess_export",
            ]
        )
        == 0
    )

    report = json.loads(json_path.read_text(encoding="utf-8"))
    assert report["run"]["run_id"] == "run_export"
    assert report["run"]["name"] == "中文演示"
    assert "\\u4e2d" not in json_path.read_text(encoding="utf-8")
    assert markdown_path.read_text(encoding="utf-8").startswith("# FirstCoder Insights: 中文演示\n")
    output = capsys.readouterr().out
    assert f"Exported trace report: {json_path}" in output
    assert f"Exported trace report: {markdown_path}" in output


def test_trace_export_refuses_existing_file_and_force_overwrites(tmp_path: Path, capsys) -> None:
    data_root = tmp_path / "data"
    _write_trace_session(
        data_root,
        "sess_force",
        [_trace_event("1", "trace_run_started", {"run_id": "run_force", "name": "fresh"})],
    )
    output_path = tmp_path / "trace.json"
    output_path.write_text("keep me", encoding="utf-8")
    base_args = [
        "trace",
        "export",
        "run_force",
        "--format",
        "json",
        "--output",
        str(output_path),
        "--data-root",
        str(data_root),
        "--session-id",
        "sess_force",
    ]

    assert main(base_args) == 1
    assert output_path.read_text(encoding="utf-8") == "keep me"
    assert "already exists" in capsys.readouterr().err

    assert main([*base_args, "--force"]) == 0
    assert json.loads(output_path.read_text(encoding="utf-8"))["run"]["run_id"] == "run_force"


def test_trace_unknown_session_and_run_return_errors_without_creating_data_root(
    tmp_path: Path,
    capsys,
) -> None:
    missing_root = tmp_path / "missing"

    assert (
        main(
            ["trace", "list", "--data-root", str(missing_root), "--session-id", "unknown_session"]
        )
        == 1
    )
    assert "session not found: unknown_session" in capsys.readouterr().err
    assert not missing_root.exists()

    data_root = tmp_path / "data"
    _write_trace_session(
        data_root,
        "sess_known",
        [_trace_event("1", "trace_run_started", {"run_id": "known_run", "name": "safe"})],
    )
    assert (
        main(
            [
                "trace",
                "show",
                "unknown_run",
                "--data-root",
                str(data_root),
                "--session-id",
                "sess_known",
            ]
        )
        == 1
    )
    error = capsys.readouterr().err
    assert "trace run not found: unknown_run" in error
    assert "safe" not in error


def test_trace_requires_session_id(tmp_path: Path, capsys) -> None:
    assert main(["trace", "list", "--data-root", str(tmp_path)]) == 2
    assert "--session-id is required" in capsys.readouterr().err


def _write_trace_session(
    data_root: Path,
    session_id: str,
    events: list[SessionEvent],
) -> None:
    store = JsonlSessionStore(data_root)
    for event in events:
        event.session_id = session_id
        store.append_event(event, maintain_index=False)


def _trace_event(
    event_id: str,
    event_type: str,
    payload: dict[str, object],
) -> SessionEvent:
    return SessionEvent(
        id=event_id,
        session_id="placeholder",
        type=event_type,
        payload=payload,
        created_at=f"2026-07-24T00:00:0{event_id}Z",
    )
