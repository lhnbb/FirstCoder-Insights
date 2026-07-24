# FirstCoder Insights Trace A/B benchmark

[中文说明](README.zh-CN.md)

For the reproducible offline Agent -> Trace -> CLI showcase, see the
[Chinese demo guide](../../docs/FIRSTCODER_INSIGHTS_DEMO.zh-CN.md). It needs no
API key and uses the production Factory/AgentChatRunner path.

This local benchmark measures the same deterministic Agent task with tracing
disabled and enabled. It uses no network or real API: a fake provider makes two
calls, and a local tool writes one artifact. Each sample has an isolated session
and workspace.

Run the default benchmark from the repository root:

```powershell
python -m benchmark.insights.runner
```

For a shorter exploratory run:

```powershell
python -m benchmark.insights.runner --iterations 10 --warmup 2 `
  --provider-delay-ms 20 --tool-delay-ms 5 `
  --output benchmark/insights/results/trace_ab-short.json
```

The default delays are 100 ms per provider call and 25 ms for the tool. Object
and session construction happens before timing. After warmup, the runner
alternates pair order (`off/on`, then `on/off`) and times only
`AgentChatRunner.run_user_turn` with `perf_counter_ns`.

The UTF-8 JSON report contains every raw sample, median, nearest-rank p95,
absolute overhead, percentage overhead, trace event count, and trace JSONL
bytes per run. The semantics section verifies equal `ChatResponse`, tool result,
transcript, and final file content. A separate safe-facade failure check verifies
that trace persistence failure does not alter the business result.

Interpret absolute and percentage overhead together. Absolute overhead is the
difference between the enabled and disabled medians; it approximates trace work
added per synthetic run. Percentage overhead divides that difference by the
disabled median, so it can look large when fake provider/tool delays are very
small and can look small when delays dominate. A noisy workstation can also
move either value, so the default run reports rather than fails.

Use an environment-specific gate only for controlled, dedicated measurements:

```powershell
python -m benchmark.insights.runner --max-overhead-percent 1
```

The process exits with code 2 only when that optional threshold is configured
and exceeded. The script never rewrites or rounds results to claim the MVP's
under-1% target.

## Local reference results

These numbers are evidence from one Windows 11 workstation, not universal
guarantees. The raw JSON files remain under `benchmark/insights/results/`.

After auxiliary Trace events stopped rebuilding the user-visible session index,
the same synchronous 8-event trace produced:

| Synthetic workload | Off median | On median | Absolute overhead | Relative overhead |
| --- | ---: | ---: | ---: | ---: |
| 2 x 20 ms provider + 5 ms tool | 117.326 ms | 124.497 ms | 7.171 ms | 6.11% |
| 2 x 100 ms provider + 25 ms tool | 282.896 ms | 294.973 ms | 12.076 ms | 4.27% |
| 2 x 1000 ms provider + 25 ms tool | 2083.814 ms | 2095.286 ms | 11.472 ms | 0.55% |

The last row is the closest of these synthetic cases to a normal network-bound
Agent run and meets the MVP's under-1% relative-overhead target. The short rows
show why absolute overhead must also be reported: the same roughly 7–12 ms of
local synchronous JSONL work becomes a large percentage when the fake workload
is only tens or hundreds of milliseconds.

The first implementation also rebuilt `session_index.json` for every auxiliary
Trace event. A storage microbenchmark attributed about 83.6% of that path to
index maintenance. Skipping index maintenance only for auxiliary events reduced
the short-run absolute overhead from 41.118 ms to 7.171 ms without changing the
canonical session JSONL, Trace replay, SessionView, or business output.
