# RFC 0001 · KB-Bench 默认单容器部署

- 状态　历史设计。数据库与 CI 范围按 [Issue #7](https://github.com/yangjingo/kb-bench/issues/7) 收窄，当前部署步骤见[部署手册](../../docker/README.md)。
- 日期　2026-12-10
- 基线　[master @ `1e88d6e`（北京时间 21:36）][base]

2026-12-11 部署调整：按用户要求移除 Supervisor，任一服务进程退出时由 Docker 重启整个容器。本文原始的子进程独立恢复与 MLflow 故障期间 API 持续可用条件需要据此更新。

本文保留原始设计和验收条件。第 1 节描述上述基线的状态。运行可靠性、MLflow 鉴权和持久化导出已由 [PR #4](https://github.com/yangjingo/kb-bench/pull/4) 合入，CLI 去重和服务层依赖清理由 [提交 a12f98f](https://github.com/yangjingo/kb-bench/commit/a12f98fbfd7294db29352a65fd93e08218e32134) 完成。本轮统计和回归结果见 [SPEC 的架构收敛复测](../spec.md#架构收敛复测)。整体端到端及目标环境验收继续由 [Issue #2](https://github.com/yangjingo/kb-bench/issues/2) 跟踪。

## 1. 问题与范围

**默认只启动一个 Compose 服务和一个容器。** 当前 `web`、`execute`、`score`、`export` 共用镜像，
却分别启动四个容器。镜像安装 `mlflow-skinny`，部署还要另启 MLflow UI 和
`python -m app.mlflow_score_runs --watch`。[Compose][compose] · [镜像][dockerfile] · [部署说明][deploy]

**已有分层有两处重复。** Worker 从 `evaluation_api.py` 导入证据封存、预期 Trial 和评分函数，
让后台作业依赖 HTTP 层。`commands.py` 共 1,170 行，注册、兼容参数、HTTP 调用及执行和提交流程混在一起。
[Worker][worker] · [CLI 命令实现][commands]

本 RFC 定义默认部署、代码边界和迁移验收。评测协议、数据模型和可信等级沿用 [现有 SPEC][spec]。

**范围外**包括新产品功能、新评测类型、分布式调度、目录重排，以及单容器 SQLite 下的隐藏集认证和不可信代码执行。

## 2. 默认运行结构

```mermaid
flowchart LR
    C["CLI"]
    B["浏览器"]
    subgraph K["默认 Compose 服务 · 单容器"]
        A["FastAPI · API 和 React 静态文件"]
        W["Worker · execute / score / export"]
        M["MLflow Tracking + UI"]
        D[("持久卷 · 评测库 / Tracking 库 / 产物")]
        A -->|提交任务、查询结果| D
        W -->|领任务、封存、落评分| D
        W -->|导出脱敏记录| M
        M -->|Tracking 元数据与产物| D
    end
    C --> A
    B --> A
    B -->|管理员访问| M
```

- **Web 和 API 同源。** 保留 `website/frontend` 的 React/TS 构建和 `website/backend` 的 Python/FastAPI。
  前端通过 API 和现有 OpenAPI 生成客户端读取数据。镜像构建时打包前端产物与 wheel，由 FastAPI 托管。
  前端构建与浏览器均无需加载 Harness。
- **进程由容器入口监督。** 同一入口初始化或迁移应用库，再启动 FastAPI、三个 Worker 和 MLflow。
  入口负责回收子进程和转发终止信号。独立重启异常退出的子进程，使用退避。健康检查区分 Web、Worker 与 Tracking 状态。
  Tracking 降级时 API 和评分继续服务，持续故障可从健康状态和日志定位。
- **复用已有队列和业务规则。** API 做鉴权、校验和入队。execute 运行登记的受信 Harness，
  score 校验证据并调用现有 Verifier，export 发送已持久化的结果。只把 Worker 依赖的共享业务逻辑移出
  路由，消除 API 与 Worker 的重复实现。现有租约、过期领取保护和重评入口继续使用。
- **完整组合进入既有计划。** 沿用 `AgentConfig = Model + Harness` 及冻结指纹；Skill 和 Knowledge
  作为 Harness 内的可选版本化组件。保持 CLI 基础安装的轻量依赖，复用 `kb_core`、HTTP transport 和现有命令入口。
  合并重复参数、请求和结果处理，兼容名称、默认值、退出码及 v1/v2 两代交互。

## 3. MLflow、数据与权限

- **同容器运行完整 Tracking Server 和 UI。** 镜像安装并锁定完整 MLflow，
  评测和 Tracking 各用独立的 SQLite 文件，证据目录和 MLflow artifact 目录分开，认证状态和上述数据均持久化。
  MLflow 通过 Tracking HTTP 接收写入，仅在宿主机回环地址发布端口。UI、Tracking API 和 artifact 下载
  均须通过授权。评测库和封存原件是权威记录。
- **共用一条可重放的导出链。** 复用数据库作业队列。托管 Trace、审核允许的外部 Trace、Verifier Assessment、
  审核反馈与发布评分 Run 由同一 export Worker 处理。事务内保存导出作业。按记录类型与其对应的 Trial attempt、
  AssessmentSet 或审核修订生成稳定键，写入目标标识并保存本地绑定。响应丢失时按稳定键查找并复用已写记录，避免重复 Run、Trace 或反馈。
  保留已有配置与评分指标，合并旧站点记录与独立 watcher 的重复写入职责，保留既有查询和历史链接。
- **导出只读获准字段。** 保留脱敏和发布审核，Trace 只反映实际采集的 span。评分在导出前落库；
  MLflow 不可用时记录待导出或失败，按退避重试并支持人工重放。重放只补导出，权威分数和审核记录由原流程维护。
- **默认只接收单机受信知识评测。** API 保留租户、所有权、令牌作用域和审核权限。
  默认模式在入队前拒绝认证及隐藏集执行。需要认证时显式使用现有隔离部署，沿用独立 Worker、受限运行环境、
  PostgreSQL 最小权限角色和原有认证条件。缺少隔离条件时拒绝作业，禁止回退到默认执行。

## 4. 迁移顺序

1. 用现有 CLI、v1/v2 API 和可信评分测试固定基线。复用现有模块抽离 HTTP 层中的共享逻辑，先在四服务部署下验证行为。
2. 将评分 Run 和 Trace/Assessment 导出接入现有队列。停止旧写入者后再启用统一导出，复用历史导出键和绑定，
   从现有记录补齐符合发布条件的积压。保留历史引用，验证原有查询和重评。
3. 先备份评测库、封存卷和 Tracking 数据，再启用单服务及持久卷。复用现有 SQLite 数据，
   联合核对任务、评分、审计、摘要和 MLflow 链接。原隔离部署通过显式配置启动。切换失败时用成套快照回滚，
   切换校验期间暂停写入。

## 5. 验收条件

| 检查 | 操作与通过条件 |
| --- | --- |
| 单容器 | 准备最小配置后，用 `docker compose --env-file docker/.env -f docker/docker-compose.yml up -d --build` 启动。相同参数下 `config --services` 和 `ps -q --status running` 均只返回一项。Web、API、wheel 下载及管理员 MLflow UI 可用。 |
| 进程监督 | 跑受信作业时终止 execute、score、export 子进程，各角色应恢复为一个实例，过期任务可重领，旧持有者无法写终态。执行 `docker compose stop` 后，入口按宽限期收尾并退出。 |
| 重建持久化 | 保存评测、评分、审核、证据摘要和 MLflow ID。执行 `docker compose down`（保留卷）再启动，逐项查询原记录，下载并校验证据与 MLflow artifact。 |
| MLflow 恢复 | 在测试中持续停用 Tracking 并完成一单评分和审核，观察待导出或失败；恢复后确认积压补齐。模拟远端写成功、本地未确认，再重复重放，目标记录仍各一份，权威评分不变。 |
| 真实记录 | 用登记的真实 Model + Harness 跑至少一道公开题，审核发布后在 MLflow UI 和 API 核对实际 span、Verifier Assessment、评分 Run 和 Trial/AssessmentSet 关联。验证记录和 artifact 中无密钥、Golden 或未经批准的原文。 |
| CI 与兼容 | 通过现有 [KB-Bench checks][ci] 的 Linux/Windows CLI、wheel、后端 SQLite/PostgreSQL、OpenAPI 兼容和前端检查；用基线客户端对照验证 v1/v2 的成功响应、错误码和相同幂等键的重试语义。 |
| 授权和认证 | 以无令牌、权限不足、跨租户、审核员和管理员分别检查读写；验证未授权用户无法从 Tracking API、UI 或 artifact URL 绕过限制。默认模式拒绝隐藏集/认证执行，带客户端证据的外部提交不能自证。显式隔离模式通过原认证及角色权限回归，缺少隔离条件的作业拒绝执行。 |

**代码压缩按同一口径复测。** 在基线和实现提交用同版本 `cloc` 统计 `git ls-files`
列出的 `src/`、`website/backend/`、`website/frontend/` 和 `docker/` 中的手写生产源码及启动脚本。
排除测试、夹具、生成的 OpenAPI/TS SDK、锁文件、构建产物、第三方代码、数据及文档。
报告各目录和 `src/bench_cli` 的有效代码行数。全范围和 `src/bench_cli` 的有效代码行数均净减少，
`commands.py` 有效代码行数至少下降 20%，统计时计入迁移后承接同一职责的新文件。
默认 Compose 服务数从 4 减到 1，日常部署所需的独立评分 watcher 从 1 减到 0。

## 参考

- 现行接口、评分及权限约定。[KB-Bench 技术规格][spec] · [部署说明][deploy]
- Tracking Server、SQLite、artifact 代理和访问控制。[MLflow Tracking Server][tracking] · [MLflow 认证][auth]

[base]: https://github.com/yangjingo/kb-bench/commit/1e88d6e0298b79f86237f8bde91e8f8289b1baa1
[compose]: ../../docker/docker-compose.yml
[dockerfile]: ../../docker/Dockerfile
[deploy]: ../../docker/README.md
[worker]: ../../website/backend/app/evaluation_worker.py
[commands]: ../../src/bench_cli/commands.py
[spec]: ../spec.md
[ci]: ../../.github/workflows/kb-bench-checks.yml
[tracking]: https://mlflow.org/docs/latest/self-hosting/architecture/tracking-server/
[auth]: https://mlflow.org/docs/latest/self-hosting/security/basic-http-auth/
