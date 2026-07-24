# FirstCoder Insights：两周 MVP 技术方案

> 可运行的离线演示、真实 Provider 命令和录屏顺序见
> [FirstCoder Insights 可复现演示](FIRSTCODER_INSIGHTS_DEMO.zh-CN.md)。

## 1. 目标

在不改变 FirstCoder 核心 Agent 行为的前提下，增加一套本地、可回放、可评测的
运行观测能力，让开发者能够回答：

- 一次任务调用了多少次模型和工具？
- 每个调用耗时多久、是否成功、为什么停止？
- 输入/输出 Token、上下文压缩量和任务轮次是多少？
- 修改策略前后，成功率、成本和延迟发生了什么变化？

两周 MVP 的验收结果是：

1. 能查看单个 Session 的运行轨迹；
2. 能导出机器可读 JSON 和人类可读 Markdown 报告；
3. 能运行一组本地 pytest benchmark；
4. 能比较 baseline 与 candidate 两组实验；
5. 有真实测试、指标和演示材料支撑简历描述。

## 2. 非目标

第一版不实现：

- 在线 SaaS、账号与权限系统；
- React/FastAPI 仪表盘；
- 分布式任务队列；
- 多 Agent 编排；
- 完整 OpenTelemetry 后端；
- 将 Prompt、模型正文、工具参数复制到 Trace 事件。

这些能力会扩大范围，但不会提高两周 MVP 的核心证明力。

## 3. 架构原则

### 3.1 复用 Session 事实日志

Trace 元数据作为新的 `SessionEvent` 追加到现有 JSONL。它们不会投影到
Provider 上下文，也不会改变 `SessionView.messages`。

这样可以保留：

- append-only 审计特性；
- Session fork/share/resume 的既有文件边界；
- 单一事实来源；
- 对旧 Session 的向后兼容。

现有回放逻辑会忽略不认识的事件，因此旧版本读取含 Trace 的 Session 时不会把它们
误当作对话消息。

### 3.2 Trace 不复制业务正文

Trace 只保存关联关系和运行指标。Prompt、响应正文、工具参数和工具结果继续由现有
消息事件保存。

Trace 事件可以引用：

- `session_id`
- `run_id`
- `span_id`
- `parent_span_id`
- `message_id`
- `tool_call_id`

这样既能回溯原始事实，又避免数据重复和额外泄露风险。

### 3.3 采集与聚合分离

建议新增 `firstcoder/insights/`：

```text
firstcoder/insights/
  models.py       # Trace envelope、span、指标模型
  recorder.py     # 追加 Trace SessionEvent
  reader.py       # 从事件重建运行轨迹
  metrics.py      # 聚合单任务指标
  report.py       # JSON / Markdown 报告
```

运行路径只负责记录原始 Trace；成功率、P95、成本等派生指标由读取端计算。避免将展示逻辑
塞入 `AgentLoop`。

## 4. Trace 契约

MVP 使用四类事件：

| 事件 | 作用 |
| --- | --- |
| `trace_run_started` | 标记一次用户任务运行开始 |
| `trace_span_started` | 标记 Provider、Tool 或 Compaction 操作开始 |
| `trace_span_completed` | 记录状态、耗时和指标 |
| `trace_run_completed` | 记录任务最终状态和停止原因 |

每个 Trace payload 都包含：

```text
schema_version
run_id
span_id（span 事件）
parent_span_id（可选）
kind
name
started_at / ended_at
duration_ms
status
attributes
metrics
```

约束：

- `duration_ms` 使用单调时钟计算，避免系统时间调整导致负值；
- 时间戳使用现有 UTC ISO 格式；
- `attributes` 只能保存低基数、非敏感元数据；
- 缺失 Token 或价格信息时保留 `None`，不能伪造为零；
- Reader 必须容忍未知字段、不完整 span 和旧 schema；
- Provider、Tool、Compaction 共享 envelope，但指标字段按 kind 解释。

## 5. MVP 指标

### 单次任务

- 任务状态与停止原因
- Agent turn 数
- Provider 调用次数、失败次数和总耗时
- 输入、输出和总 Token
- Tool 调用次数、失败次数和总耗时
- 各 Tool 名称的调用分布
- Compaction 次数、压缩前后 Token 和节省比例
- 任务总耗时

### 实验组

- Task Success Rate
- First-pass Success Rate（数据允许时）
- 平均/P50/P95 总耗时
- 平均 Token / Task
- 平均 Token / Success
- Tool Error Rate
- 平均 Agent turns
- Context Reduction Rate

成本估算放在报告层，通过可配置模型价格表计算；未知模型不输出虚假成本。

## 6. 接入位置

后续埋点只允许出现在少数稳定边界：

- Run：一次不被人工等待打断的 Agent 执行 segment；
- Provider：统一的 provider decorator，覆盖 complete/acomplete/astream；
- Tool：Agent 层统一工具执行路径；
- Compaction：现有 `compaction_completed` 事件可直接聚合，优先避免重复埋点。

不能在每个具体 Provider、每个具体 Tool 内分别实现一套计时逻辑。

### 6.1 Run segment 语义

一次新用户输入开启一个 Run。遇到权限确认或 `ask_user` 时，本段 Run 以 `waiting`
完成；用户回答后开启新的 resume Run，并通过低基数属性关联原请求。

这样可以：

- 不把人的等待时间算入 Agent latency；
- 不依赖跨进程单调时钟；
- 进程重启后仍能把旧 Run 识别为 incomplete；
- 在实验报告层按 session/turn/task 聚合多个 segment。

### 6.2 Provider decorator

Provider Trace 通过统一 decorator 采集，不修改 OpenAI/Anthropic 等具体适配器。
decorator 必须覆盖同步、异步和流式调用，并在当前没有 active Run 时零事件透传。
任务边界分类等隐藏 Provider 调用也必须计入调用次数和 Token，否则报告会低估真实成本。

### 6.3 失败隔离

Trace 是辅助能力，不能改变 Agent 结果。接入层采用 fail-open：

```text
trace 成功 -> 继续记录
trace 失败 -> 发出本地诊断、停用本段 trace、核心流程继续
```

底层 `TraceRecorder` 保持严格异常语义，便于测试持久化一致性；上层 safe facade
负责吞掉观测异常。不得吞掉 Provider、Tool 或 Agent 自身的业务异常。

当前 `firstcoder/app/runtime.py` 有用户未提交的注释修改。开发任务不得覆盖、清理或
格式化该文件；需要接入 Run 时由主线程单独协调。

### 6.4 性能预算

- 不增加 Provider 调用和 Token；
- Trace 关闭时只允许常量级分支开销；
- 普通 Agent 任务开启 Trace 后端到端耗时增幅目标低于 1%；
- 不在热路径计算 P95、成本或实验组统计；
- 使用 Fake Provider/Tool 对开启与关闭状态做重复 A/B 测量；
- 若同步事件追加超出预算，再基于证据评估批量写入，不提前增加异步复杂度。

## 7. 两周拆分

### 第 1～2 天：契约与持久化

- Trace 模型、schema version 和状态枚举；
- Recorder 追加事件；
- Reader 重建 run/span；
- 正常、不完整、未知字段和旧 Session 兼容测试。

### 第 3～5 天：Provider 与 Tool 埋点

- complete/streaming 统一计时；
- Token usage 采集；
- Tool 执行状态和耗时；
- 错误、取消和等待用户输入状态；
- 接入测试。

### 第 6～7 天：单任务指标与 CLI

- 指标聚合；
- `trace list/show/export`；
- JSON 和 Markdown 输出；
- 文档示例。

### 第 8～10 天：实验比较

- 复用 local pytest benchmark；
- baseline/candidate 实验标识；
- 多任务统计；
- compare 报告。

### 第 11～12 天：真实优化

- 跑基线；
- 选择一个上下文或工具策略；
- 做对照实验；
- 分析失败样本。

### 第 13～14 天：质量与作品包装

- CI、回归测试和兼容性测试；
- 架构图、README、演示脚本；
- 真实指标；
- 简历描述和面试问答。

## 8. 首个开发任务验收标准

“Trace 数据模型与持久化基础”完成时必须满足：

1. 新增 `firstcoder/insights/`，不得修改 AgentLoop、Provider、Tool 和 TUI；
2. 模型支持稳定的 `to_dict/from_dict`；
3. Recorder 使用现有 `JsonlSessionStore` 追加四类 Trace 事件；
4. Reader 能按 `run_id` 重建已完成和未完成的 run/span；
5. 不保存 Prompt、模型正文、工具参数或工具结果副本；
6. 未知字段和未知 Trace 事件不会导致读取失败；
7. 测试覆盖正常完成、错误完成、缺失 completed、多个 run 和兼容旧 Session；
8. 只运行并报告相关测试，不提交、不覆盖用户已有修改。

## 9. 两周最终完成定义

只有同时满足以下条件才算完成：

- 功能能从干净环境运行；
- 全量测试通过；
- 至少一组 baseline/candidate 真实结果；
- 报告中的数字能追溯到原始 Session 事件；
- README 明确说明上游项目和个人二次开发范围；
- 用户能够用五分钟讲清 Trace 数据流、兼容策略和一次真实优化。
