# Harness 接入指南

KB-Bench 分别提供体验场和可提交评测。体验场的 Harness 注册与流式输出由 `src/harness` 实现。可提交评测以冻结 AgentConfig、证据束和独立 Verifier 为准。

## 体验场

后端调用 `src/harness/registry.py` 解析命令，按环境变量 `KB_HARNESS_<KEY>_CMD`、系统 PATH、前端 npm 安装目录的顺序寻找可执行文件。当前接口支持 Pi、OpenCode、Claude Code、DSH 等配置，具体可用性以探测结果为准。

`provider_config.py` 负责为支持的运行器生成网关接入配置，`cli_runner.py` 负责子进程执行和超时，`cli_parsers.py` 将原始输出转成 ChatEvent。设置服务端配置后重启 API。体验场可以从站点探测面板查看网关与 Harness 状态，接口为 `GET /api/v1/playground/probe`。使用 API 直连时会标记实际执行方式。

新增体验场 Harness 时补充命令模板、事件解析和凭据配置，再检查探测结果和流式输出。

## 可提交评测

| 适配器 | 配置与执行 |
|---|---|
| `pi-local` | 通过 `init-agent` 写入精确模型 ID、网关摘要及 Pi 版本。评测从已确认的环境读取网关及凭据，使用独立 Pi 配置运行。 |
| `subprocess` | 受控 Worker 按注册表约束版本、命令、制品摘要、运行环境和允许的凭据变量。 |
| `sandbox` | 管理员登记隔离根文件系统及固定模型，认证 Worker 在受控环境内执行。 |
| 外部答卷 | 记录实际 Harness 名称与版本，按冻结计划生成证据。服务端独立核验答案。 |

本地和托管运行通过 `src/harness/evaluation.py` 打开 Harness 会话。Pi 版本探测和适配器位于 `src/harness/pi.py`。评测只传递数据集提供的题目和选项，不附加作答指令，也不强制禁用 Pi 工具。创建计划前明确确认模型、供应商、运行方式和 Harness 版本。使用本机 Pi 时，对照 `doctor` 的 `harness.version`，预览发现配置变化时重新确认。外部 Harness 按 [CLI 指引](cli.md#提交已有答卷) 组织证据。

Pi 和注册运行器共用 `runner_io.py` 管理进程、超时、心跳和输出上限，各自解析原生输出并通过统一会话接口返回结果。Pi 使用临时工作目录和临时配置目录；模型或工具的默认上下文取决于该运行环境。

受控 `subprocess` 从 stdin 读取一个任务请求，执行后在 stdout 返回 JSON。答卷使用 `output.answer`，可选 `output.citations`、`metrics`、`spans` 和 `trace_steps`。缺失的观测保持未知。执行选项、时间和资源限额由冻结计划提供。

带证据的任务引用知识快照。Worker 从 `KB_EVAL_KNOWLEDGE_ROOT/<tenant-sha256>/<snapshot-sha256>.jsonl` 读取冻结语料，每行包含 `id` 和 `text`。配置 `harness.knowledge` 的 `snapshot`、`index_snapshot` 和 `retrieval`，执行端将命中片段作为 `knowledge_context` 提供给运行器。评分端独立核验实际交付片段与答案引用。

[部署受控及认证 Worker](../docker/README.md#postgresql-与评测隔离) · [独立评分与追踪规格](spec.md)
