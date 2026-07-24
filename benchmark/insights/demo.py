"""Deterministic, offline FirstCoder Insights demonstration.

This module intentionally enters through ``create_firstcoder_app`` and
``AgentChatRunner``.  The fake provider only replaces the network boundary; all
agent-loop, tool-event, tracing, and session-storage code is the production
path.
"""

from __future__ import annotations

import argparse
import re
import sys
from dataclasses import dataclass
from pathlib import Path

from firstcoder.app.factory import create_firstcoder_app
from firstcoder.config.settings import AppConfig
from firstcoder.context.store import JsonlSessionStore
from firstcoder.insights.reader import TraceReader
from firstcoder.providers.base import ChatProvider
from firstcoder.providers.types import (
    ChatRequest,
    ChatResponse,
    ProviderCapabilities,
    TokenUsage,
    ToolCall,
    ToolDefinition,
)
from firstcoder.tools.types import Tool, ToolResult


DEFAULT_DATA_ROOT = Path(".firstcoder") / "insights-demo"
DEFAULT_SESSION_ID = "insights-demo"
DEMO_PROMPT = "请用本地工具计算 19 + 23，并给出最终结果。"
DEMO_ANSWER = "离线 Demo 完成：19 + 23 = 42。"
_SESSION_ID_PATTERN = re.compile(r"^[A-Za-z0-9][A-Za-z0-9._-]{0,127}$")


@dataclass(frozen=True, slots=True)
class DemoResult:
    data_root: Path
    session_id: str
    run_id: str
    answer: str
    provider_calls: int
    tool_results: tuple[ToolResult, ...]


class OfflineDemoProvider(ChatProvider):
    """Two-response queue provider with no networking surface."""

    capabilities = ProviderCapabilities(supports_tools=True, supports_streaming=False)

    def __init__(self) -> None:
        self.requests: list[ChatRequest] = []

    @property
    def name(self) -> str:
        return "offline-demo"

    @property
    def model(self) -> str:
        return "deterministic-v1"

    def complete(self, request: ChatRequest) -> ChatResponse:
        self.requests.append(request)
        if len(self.requests) == 1:
            return ChatResponse(
                provider=self.name,
                model=self.model,
                content="",
                tool_calls=[
                    ToolCall(
                        id="offline_add_1",
                        name="demo_add",
                        arguments={"left": 19, "right": 23},
                    )
                ],
                finish_reason="tool_calls",
                usage=TokenUsage(input_tokens=12, output_tokens=4, total_tokens=16),
            )
        if len(self.requests) == 2:
            tool_messages = [message for message in request.messages if message.role == "tool"]
            if not tool_messages or "42" not in tool_messages[-1].content:
                raise AssertionError("the production agent loop did not return the tool result")
            return ChatResponse(
                provider=self.name,
                model=self.model,
                content=DEMO_ANSWER,
                finish_reason="stop",
                usage=TokenUsage(input_tokens=20, output_tokens=10, total_tokens=30),
            )
        raise AssertionError("offline demo provider received more than two calls")


class _NoMcpManager:
    """Factory-compatible MCP boundary that performs no discovery or I/O."""

    def __init__(self, _configs: tuple) -> None:
        pass

    def connect_all_in_background(self) -> None:
        pass

    def tools(self) -> tuple:
        return ()

    def close(self) -> None:
        pass


def run_demo(
    *,
    data_root: str | Path = DEFAULT_DATA_ROOT,
    session_id: str = DEFAULT_SESSION_ID,
    reuse_session: bool = False,
    project_root: str | Path = ".",
    insights_enabled: bool = True,
) -> DemoResult:
    """Run the deterministic agent task and return its trace identity.

    Existing sessions are rejected unless ``reuse_session`` is explicit.
    Reuse is append-only: it creates another Run and never truncates JSONL.
    """

    if not _SESSION_ID_PATTERN.fullmatch(session_id):
        raise ValueError(
            "session id must use 1-128 ASCII letters, digits, dots, underscores, or hyphens"
        )
    resolved_data_root = Path(data_root).expanduser().resolve()
    session_path = resolved_data_root / "sessions" / f"{session_id}.jsonl"
    if session_path.exists() and not reuse_session:
        raise FileExistsError(
            f"session already exists: {session_path}; choose --session-id or pass --reuse-session"
        )

    store = JsonlSessionStore(resolved_data_root)
    before_run_ids = {
        run.run_id for run in TraceReader(store=store).list_runs(session_id)
    }
    provider = OfflineDemoProvider()
    tool_results: list[ToolResult] = []

    def add(*, left: int, right: int) -> ToolResult:
        result = ToolResult(
            name="demo_add",
            ok=True,
            content=f"{left} + {right} = {left + right}",
            data={"sum": left + right},
        )
        tool_results.append(result)
        return result

    tool = Tool(
        definition=ToolDefinition(
            name="demo_add",
            description="Add two integers locally without filesystem or network access.",
            parameters={
                "type": "object",
                "properties": {
                    "left": {"type": "integer"},
                    "right": {"type": "integer"},
                },
                "required": ["left", "right"],
                "additionalProperties": False,
            },
        ),
        executor=add,
    )
    app = create_firstcoder_app(
        project_root=project_root,
        data_root=resolved_data_root,
        provider=provider,
        session_id=session_id,
        tools=[tool],
        app_config=AppConfig(provider_name=provider.name, env={}),
        mcp_manager_factory=_NoMcpManager,
        insights_enabled=insights_enabled,
    )
    try:
        response = app.chat_runner.run_user_turn(DEMO_PROMPT)
    finally:
        app.on_unmount()

    runs = TraceReader(store=store).list_runs(session_id)
    new_runs = [run for run in runs if run.run_id not in before_run_ids]
    if insights_enabled:
        if len(new_runs) != 1:
            raise RuntimeError(f"expected one new trace Run, found {len(new_runs)}")
        run_id = new_runs[0].run_id
    else:
        run_id = ""
    return DemoResult(
        data_root=resolved_data_root,
        session_id=session_id,
        run_id=run_id,
        answer=response.content,
        provider_calls=len(provider.requests),
        tool_results=tuple(tool_results),
    )


def build_parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(
        description="Run a deterministic offline Agent -> Trace -> CLI demo."
    )
    parser.add_argument(
        "--data-root",
        type=Path,
        default=DEFAULT_DATA_ROOT,
        help="Session data directory (default: .firstcoder/insights-demo).",
    )
    parser.add_argument(
        "--session-id",
        default=DEFAULT_SESSION_ID,
        help="Session id (default: insights-demo).",
    )
    parser.add_argument(
        "--reuse-session",
        action="store_true",
        help="Append a new Run to an existing session; never truncates it.",
    )
    return parser


def main(argv: list[str] | None = None) -> int:
    args = build_parser().parse_args(argv)
    try:
        result = run_demo(
            data_root=args.data_root,
            session_id=args.session_id,
            reuse_session=args.reuse_session,
        )
    except (FileExistsError, ValueError, RuntimeError) as error:
        print(f"error: {error}", file=sys.stderr)
        return 1

    data_root = _powershell_quote(str(result.data_root))
    session_id = _powershell_quote(result.session_id)
    run_id = _powershell_quote(result.run_id)
    export_path = _powershell_quote(
        str(result.data_root / "exports" / f"{result.run_id}.md")
    )
    print("FirstCoder Insights offline demo completed.")
    print(f"Answer: {result.answer}")
    print(f"Provider calls: {result.provider_calls}")
    print(f"Tool calls: {len(result.tool_results)}")
    print(f"Session ID: {result.session_id}")
    print(f"Run ID: {result.run_id}")
    print("")
    print("Next commands (PowerShell):")
    print(
        "python -m firstcoder trace list "
        f"--data-root {data_root} --session-id {session_id}"
    )
    print(
        "python -m firstcoder trace show "
        f"{run_id} --data-root {data_root} --session-id {session_id}"
    )
    print(
        "python -m firstcoder trace export "
        f"{run_id} --format markdown --output {export_path} "
        f"--data-root {data_root} --session-id {session_id}"
    )
    return 0


def _powershell_quote(value: str) -> str:
    return "'" + value.replace("'", "''") + "'"


if __name__ == "__main__":
    raise SystemExit(main())
