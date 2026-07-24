# FirstCoder Insights 可复现演示

这份指南面向没有真实 API Key 的面试官和开发者。离线 Demo 会完整经过：

```text
create_firstcoder_app
  -> AgentChatRunner
  -> 确定性离线 Provider（调用 2 次）
  -> 本地 demo_add Tool（调用 1 次）
  -> Tracing Provider / Tool 事件
  -> Session JSONL
  -> trace list / show / export
```

离线 Provider 只替换网络边界，不会手工调用 `TraceRecorder` 伪造事件。Agent 循环、工具执行、
Trace 装饰器和 Session 存储都是 FirstCoder 的真实运行链路。

## 1. 环境准备

需要 Python 3.11 或更高版本。在仓库根目录运行：

```powershell
python -m venv .venv
.\.venv\Scripts\Activate.ps1
python -m pip install -e .
```

如果 PowerShell 执行策略不允许激活虚拟环境，也可以始终使用：

```powershell
.\.venv\Scripts\python.exe -m benchmark.insights.demo
```

Linux/macOS 可将上述 Python 路径替换为 `.venv/bin/python`。其余参数保持不变。

## 2. 无 API Key 的离线 Demo

默认数据目录是仓库下的 `.firstcoder/insights-demo`，默认 Session ID 是
`insights-demo`：

```powershell
python -m benchmark.insights.demo
```

为了让演示产物完全隔离，建议录屏时显式指定两个参数：

```powershell
$dataRoot = ".firstcoder\interview-insights-demo"
$sessionId = "interview-insights-demo"
python -m benchmark.insights.demo `
  --data-root $dataRoot `
  --session-id $sessionId
```

成功后会输出业务回答、Provider/Tool 调用次数、Session ID、Run ID，以及可直接复制的
`list/show/export` 命令。正常业务回答固定为：

```text
离线 Demo 完成：19 + 23 = 42。
```

### 重复运行规则

Demo 默认拒绝写入已经存在的 Session，并提示选择新的 `--session-id`。它不会悄悄截断或
覆盖 JSONL。如果确实要在同一 Session 下追加一个新 Run，必须明确添加：

```powershell
python -m benchmark.insights.demo `
  --data-root $dataRoot `
  --session-id $sessionId `
  --reuse-session
```

`--reuse-session` 是追加，不是覆盖；此后 `trace list` 会看到多个 Run。Session ID 仅接受
ASCII 字母、数字、点、下划线和连字符，避免路径歧义。

## 3. 查看和导出 Trace

先从 Demo 输出复制 Run ID：

```powershell
$runId = "run_替换为实际值"
```

然后运行：

```powershell
python -m firstcoder trace list `
  --data-root $dataRoot `
  --session-id $sessionId

python -m firstcoder trace show $runId `
  --data-root $dataRoot `
  --session-id $sessionId

python -m firstcoder trace export $runId `
  --format markdown `
  --output ".firstcoder\interview-insights-demo\exports\$runId.md" `
  --data-root $dataRoot `
  --session-id $sessionId
```

也可以把 `--format markdown` 改成 `--format json`。导出目标已存在时命令会拒绝覆盖；
确认需要替换后才添加 `--force`。

一次在 Windows PowerShell 上核对过的精简输出保存在
[`benchmark/insights/demo-output.txt`](../benchmark/insights/demo-output.txt)。Run ID、时间和
耗时每次都会变化，稳定语义应是：

- Run 状态为 `success` 且 `Complete: yes`；
- Provider calls 为 2，Tool calls 为 1；
- Span 时间线依次包含 `provider/complete`、`tool/demo_add`、`provider/complete`；
- Token 汇总为固定的 input 32、output 14、total 46。

## 4. 使用真实 Provider 演示 `--insights`

先按项目配置说明准备真实 Provider 和 API Key；可用以下命令检查生效配置（不会打印
密钥）：

```powershell
python -m firstcoder config show
```

然后显式启用 Insights。`--insights` 是 opt-in，不加该参数时 CLI 默认不会记录 Trace：

```powershell
$liveDataRoot = ".firstcoder\interview-live"
$liveSessionId = "interview-live"
python -m firstcoder `
  --project . `
  --data-root $liveDataRoot `
  --session-id $liveSessionId `
  --insights `
  --message "先读取 pyproject.toml，再用一句话说明项目用途。"
```

运行结束后使用同样的 CLI：

```powershell
python -m firstcoder trace list `
  --data-root $liveDataRoot `
  --session-id $liveSessionId
```

从列表复制实际 Run ID，再执行 `trace show` 或 `trace export`。如果希望展示 Tool span，
应选择一个会触发本地工具的任务；工具是否执行仍由真实模型决策。

## 5. 隐私边界

Insights Trace 与完整 Session 的边界需要区分：

- Trace 只记录运行、Provider、Tool 的状态、时间、调用计数、Token 数及少量低基数元数据；
  Tracing Provider 不复制 prompt 或模型回复，Tool span 不复制参数或结果正文。
- 常规 Session JSONL 仍是 Agent 的业务记录，会包含用户消息、模型消息和工具结果。它位于
  `--data-root\sessions\<session-id>.jsonl`，不应作为公开演示附件直接上传。
- `trace export` 生成的是 Trace 报告，不是完整对话导出；发布前仍应人工检查。
- 离线 Demo 不读取 API Key、不连接网络；真实 Provider 流程会把任务内容发送给所配置的
  Provider，这是 Provider 调用本身的正常边界。
- 所有 Insights 数据都保存在指定的本地 `--data-root`，项目不会自动远程发布。

## 6. 常见错误

`session already exists`

: 默认保护生效。换一个 `--session-id`；若希望在同一 Session 追加 Run，明确使用
  `--reuse-session`。

`session not found`

: `trace` 命令的 `--data-root` 或 `--session-id` 与运行 Demo 时不一致。优先复制 Demo
  自动打印的完整命令。

`trace run not found`

: Run ID 属于另一个 Session，或复制不完整。先执行 `trace list`。

`output file already exists`

: 换一个导出路径；只有确认覆盖时才使用 `--force`。

`No module named benchmark.insights.demo`

: 当前目录不是仓库根目录，或项目尚未安装。回到仓库根目录并执行 `python -m pip install -e .`。

真实 Provider 报 API Key/认证错误

: 这不影响离线 Demo。使用 `python -m firstcoder config show` 核对 Provider、模型和 Key
  环境变量名称，再重新运行真实 Provider 流程。

PowerShell 多行命令解析异常

: 反引号必须是该行最后一个字符，后面不能有空格。也可以把命令写成单行。

PowerShell 将输出保存到变量或重定向到文件时出现中文乱码

: 这是 Windows 控制台与 Python 子进程编码不一致造成的显示问题，不代表 Trace JSONL
  损坏。运行 Demo 前执行 `$env:PYTHONUTF8 = "1"`，再重新运行或录制命令。正常直接输出
  不受影响；Trace 与导出报告始终使用 UTF-8。

## 7. 3–5 分钟录屏顺序

1. **约 40 秒：说明真实链路。** 打开 `benchmark/insights/demo.py`，指出仅 Provider
   边界是确定性替身，入口仍是 Factory/`AgentChatRunner`，工具是无网络的整数加法。
2. **约 60 秒：运行离线任务。** 使用新的 Session ID，展示固定业务回答、2 次 Provider
   和 1 次 Tool 调用，以及自动打印的后续命令。
3. **约 60 秒：展示可观测性闭环。** 依次运行 `trace list` 和 `trace show`，重点指向完整
   Run、三段时间线和 Token 汇总。
4. **约 40 秒：导出与隐私。** 导出 Markdown，说明报告不包含 prompt、工具参数或结果
   正文，同时提醒完整 Session JSONL 仍属于敏感业务数据。
5. **约 40 秒：切换真实 Provider。** 展示同一个 CLI 只需配置 Key 并加 `--insights`；
   不必现场消耗额度时，可只展示命令和 `config show`。

最值得讲的不是“有一张报表”，而是：离线可复现仍走生产 Agent 链路；Trace 是明确
opt-in 且不改变业务结果；同一份本地 Session 产物可被 CLI 继续 list/show/export。
