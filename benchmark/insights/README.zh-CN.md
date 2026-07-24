# FirstCoder Insights Trace A/B 性能测试

[English](README.md)

需要演示完整的 `Agent -> Trace -> list/show/export` 闭环时，请使用
[中文可复现演示指南](../../docs/FIRSTCODER_INSIGHTS_DEMO.zh-CN.md)。离线演示不需要 API
Key，并复用生产 Factory/`AgentChatRunner` 链路。

这组本地基准测试用于比较同一个确定性 Agent 任务在关闭和启用 Trace
时的性能差异。测试不访问网络，也不调用真实模型 API：模拟 Provider
固定调用两次，本地工具固定写入一个产物。每个测试样本都使用相互隔离的
Session 和工作区。

## 如何运行

在仓库根目录运行默认基准：

```powershell
python -m benchmark.insights.runner
```

如需快速验证，可以缩短测试轮数和模拟耗时：

```powershell
python -m benchmark.insights.runner --iterations 10 --warmup 2 `
  --provider-delay-ms 20 --tool-delay-ms 5 `
  --output benchmark/insights/results/trace_ab-short.json
```

默认情况下，每次 Provider 调用模拟耗时 100 ms，工具执行模拟耗时
25 ms。对象和 Session 的构造发生在计时开始之前。预热结束后，测试器会
交替执行两组测试的顺序（先 `off/on`，下一轮再 `on/off`），并使用
`perf_counter_ns` 只测量 `AgentChatRunner.run_user_turn` 的执行时间。
交替顺序可以减少系统温度、缓存和后台负载随时间变化造成的偏差。

## 报告包含什么

测试会生成 UTF-8 JSON 报告，其中包含：

- 每一轮的原始耗时样本；
- 中位数和 nearest-rank p95；
- Trace 带来的绝对耗时与相对开销；
- 每次 Run 产生的 Trace 事件数；
- 每次 Run 写入的 Trace JSONL 字节数；
- 业务语义一致性检查结果。

语义检查会确认 Trace 开关前后的 `ChatResponse`、工具结果、会话记录和
最终文件内容完全一致。测试还会单独模拟 Trace 持久化失败，验证安全门面
能够自动降级，且不会改变 Agent 的业务结果。

## 如何理解性能数字

需要同时观察绝对开销和相对开销：

- **绝对开销**：启用 Trace 与关闭 Trace 的中位耗时之差，近似表示一次
  模拟 Run 新增的本地记录成本。
- **相对开销**：绝对开销除以关闭 Trace 时的中位耗时。当模拟的模型和
  工具执行非常短时，少量固定写入成本也会显示为较大的百分比；当任务主要
  等待网络或模型时，相同的固定成本所占比例会明显下降。

工作站后台负载也可能使结果发生波动，因此默认基准只报告结果，不会因为
超过某个百分比而失败。

只有在环境稳定、机器专用于测量时，才建议添加性能门槛：

```powershell
python -m benchmark.insights.runner --max-overhead-percent 1
```

只有显式设置门槛且测试结果超过门槛时，进程才会以退出码 2 结束。脚本不会
修改或四舍五入测试结果来迎合 MVP 的“相对开销低于 1%”目标。

## 本机参考结果

以下数据来自一台 Windows 11 工作站，只能作为本项目的实验依据，不能视为
适用于所有机器的性能保证。原始 JSON 报告保存在
`benchmark/insights/results/`。

在辅助 Trace 事件不再重复重建面向用户的 Session 索引后，同步写入 8 个
Trace 事件得到以下结果：

| 模拟工作负载 | 关闭 Trace 中位数 | 启用 Trace 中位数 | 绝对开销 | 相对开销 |
| --- | ---: | ---: | ---: | ---: |
| 2 × 20 ms Provider + 5 ms 工具 | 117.326 ms | 124.497 ms | 7.171 ms | 6.11% |
| 2 × 100 ms Provider + 25 ms 工具 | 282.896 ms | 294.973 ms | 12.076 ms | 4.27% |
| 2 × 1000 ms Provider + 25 ms 工具 | 2083.814 ms | 2095.286 ms | 11.472 ms | **0.55%** |

最后一组更接近以网络等待为主的常规 Agent 任务，达到了 MVP“相对性能开销
低于 1%”的目标。前两组说明了为什么必须同时报告绝对开销：本地同步 JSONL
写入的固定成本约为 7–12 ms，当模拟业务本身只有几十或几百毫秒时，它自然
会占据更高的百分比。

## 性能瓶颈与优化

第一版实现会在每一个辅助 Trace 事件写入后重建 `session_index.json`。
存储层微基准显示，索引维护约占该写入路径耗时的 83.6%。

优化方案只让辅助 Trace 事件跳过索引维护，普通业务事件仍维持原有行为。
优化后，短任务的绝对开销从 41.118 ms 降至 7.171 ms，同时保持以下结果
不变：

- Session 的规范 JSONL 数据；
- Trace 回放结果；
- `SessionView`；
- Agent 的回复、工具执行结果和最终业务产物。

这次优化的关键并不是“关闭功能换取速度”，而是识别并移除辅助观测数据
触发的无效重复工作。
