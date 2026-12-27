# Harness 接入指南

KB-Bench 分别提供体验场和可提交评测。体验场的 Harness 注册与流式输出由 `src/harness` 实现。可提交评测以冻结 AgentConfig、证据束和独立 Verifier 为准。

## 体验场

后端调用 `src/harness/registry.py` 解析命令，按环境变量 `KB_HARNESS_<KEY>_CMD`、系统 PATH、前端 npm 安装目录的顺序寻找可执行文件。当前接口支持 Pi、OpenCode、Claude Code、DSH 等配置，具体可用性以探测结果为准。

`provider_config.py` 负责为支持的运行器生成网关接入配置，`cli_runner.py` 负责子进程执行和超时，`cli_parsers.py` 将原始输出转成 ChatEvent。设置服务端配置后重启 API。体验场可以从站点探测面板查看网关与 Harness 状态，接口为 `GET /api/v1/playground/probe`。只列出已安装的 CLI。

新增体验场 Harness 时补充命令模板、事件解析和凭据配置，再检查探测结果和流式输出。

## 可提交评测

正式评测只接收外部答卷或产物。Pi、Claude Code、IDE 或自定义程序都由参评者自行运行，无需向 KB-Bench 注册运行器。用实际模型和 Harness 版本填写 AgentConfig，依照[预览与冻结](cli.md#预览与冻结)取得计划。

每个 Trial 按计划中的题号和轮次记录结果。答卷使用 `output.answer` 和可选的 `output.citations`。客户端可附带 Trace、耗时与费用，未观测的值保留未知。服务端独立评分，审核只确认发布的评分版本。Terminal-v2 按[产物指引](cli.md#提交-terminal-v2-产物)提交。

升级时请从配置中移除 `harness.knowledge`。平台已停用托管知识库检索，非空配置会返回 `RETRIEVAL_REMOVED`。旧版绑定知识快照的题集、计划和成绩可查询。要继续评测，请将所需材料随题集提供，发布新版本并重新创建计划。

[单机部署与数据保存](../docker/README.md#数据保存与迁移) · [独立评分与追踪规格](spec.md)
