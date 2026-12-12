# KB-Bench 技术规格

| 项目 | 内容 |
|---|---|
| 状态 | 设计规格。已实现边界和待验收条件见本文末尾。 |
| 评审对象 | KB-Bench 开发、评测、平台与运维团队 |
| 首期交付 | Knowledge track 的发现、执行、证据提交、可信评分、对比与榜单 |
| 资料边界 | 本文定义目标接口、Schema 和验收条件。内网 CodeHub 源码与现网 API 仍需联调核查。 |

## 1. 目标与范围

KB-Bench 记录更换 Model 或 Harness 后的能力变化、作答覆盖和执行用时。AgentConfig 是实验对象，冻结的 Evaluation Plan 是实验条件，Assessment 是可审计的评分结果，榜单是这些记录的派生读模型。

首期实现 Knowledge 的客观题与证据核验。Coding 与算子评测共享 Task、Trial、Artifact、Verifier 契约，后续增加分别基于测试与硬件环境的适配器。不同 track 各自冻结口径。MCP、任意用户提供的可执行评分器、跨 track 总分暂不属于首期。正式档的隐藏集准入单独验收，先跑通公开集闭环。

## 2. CLI 工作流

CLI 从冻结评测集和 AgentConfig 创建计划，再执行评测或提交证据束。服务端独立评分，管理员按提交 ID 和评分修订审核。命令、鉴权和接口检查见 [CLI 使用说明](cli.md)。

## 3. 评测对象与计划身份

- **组合身份。** `AgentConfig = Model + Harness`。Model 固化 provider、名称、真实 snapshot 或解析策略、解码参数。Harness 固化发行版本与 commit 或镜像 digest、适配器版本、提示词摘要、工具与权限配置、执行策略。Skill 与 Knowledge 是 Harness 内可选组件。Skill 固化包版本与内容 digest。Knowledge 固化语料和索引快照、检索器配置、embedding/reranker 版本和 `top_k`。默认参数在创建计划前填充。
- **身份计算。** 对解析后的 `agent_config/v2` 结构按固定规范序列化再 SHA-256，保留有语义的列表顺序，只对定义为集合的字段排序。统一 Unicode 和数值表示规则，采用 canonical JSON（候选 RFC 8785）并在 CI 固定测试向量。身份哈希排除 Token、凭据引用、注释、显示标签、追踪目的地。将环境差异与凭据权限配置的有效策略版本写入计划，审计引用按权限可见。模型只有滚动别名时保存请求/响应标识与时间，标记 `floating`，首期无正式准入。
- **计划与运行。** `plan_id` 指向已固化的输入与期限。计划快照绑定 `dataset_digest`、有序任务清单、`profile/version`、预算与重试策略、重复轮数与种子、verifier/rules digest、执行环境和 `agent_config_id`。`evaluation_id` 每次实际创建独立分配。同一配置与计划可以重复执行。每个 `(evaluation_id, task_id, repeat_index)` 是一个计划 Trial，`execution_attempt` 是技术重试在同一 Trial 下的序号。重复轮次计入分母，重试轮次保留审计且只贡献一次判定。
- **控制变量。** Model × Harness 观察使用固定计划，并记录各 Harness 的有效配置。Skill 或 Knowledge 消融从同一配置派生，只改对应 Harness 字段。对比输出共同任务数、每题变化、百分点、成本和数据来源。存在条件差异时显示差异字段，跨计划分数用于浏览，正式排名与 paired delta 只使用匹配的评测条件。差异是归因线索，随机性或模型版本漂移仍需复测。

## 4. 数据、冻结与 Profile

| 资源 | 规则 |
|---|---|
| DatasetVersion | `track@version` 是稳定引用。`draft → frozen → retired`。草稿可批量导入，冻结前检查 schema、ID 唯一、题型与规则匹配、证据可解析和 accepted 集合。冻结事务唯一绑定 manifest digest，原版本字节保留，修题或更换 Golden 发行新版本。退役影响新计划准入，历史记录继续可查。 |
| DatasetManifest | `schema_version, track, version, source_revision, visibility, task_count, files[]`。`files[]` 固定相对路径、大小及原始字节 SHA-256。manifest digest 来自 canonical manifest，摘要字段自身排除。`evalset.jsonl` 文件摘要随清单保存。发布含权限拆分的内部 manifest，外发仅含授权文件的下载 manifest。 |
| Task | 主键 `(dataset_version_id, task_id)`。包含难度 L1–L5、题型、领域、策略标签、题干、输出 Schema、公开的证据引用规则、关联评分规则。难度描述任务复杂度，首期可沿用现有标签。服务端按冻结条目聚合维度。 |
| Public / hidden | 公开集的下载 JSONL 只提供题干、选项及作答所需的字段。下载 manifest 记录公开文件摘要，并引用原冻结版本摘要。正式隐藏集的题干由受控 Trial 按需注入。Golden、评测规则私有参数和证据映射只交给可信 Verifier。隐藏集禁止复用已公开的同题与近重复题，发布前执行重叠审查。公开 API、题库、榜单、错误、trace 和下载均按可见性过滤。 |

| Profile | 冻结范围与预算 | 执行与反馈 |
|---|---|---|
| `smoke` | 固定小样本，短超时，部署版本配置题量 | 本地或受控执行，快速定位接入故障 |
| `capability` | 按题型、难度或领域过滤后冻结所选任务 | 支持调参实验，显示过滤条件 |
| `regression` | 预定义回归清单、基线、预算和门禁策略 | 产出配对比较，CI 门禁由显式 flag 启用 |
| `full` | 某开发集全部 ACCEPTED 题，固定重复与预算 | 受控实验和产物评测分层展示 |
| `certified` | 冻结隐藏集、独立运行环境、评分规则、次数、预算 | 仅受控执行，按权限返回汇总，完整覆盖与审核后进入正式榜单 |

计划在提交前计算任务数、Trial 数、并发/超时和 token 或费用上限，未提供估价时返回未知及原因。`certified` 禁止客户端过滤、跳题、调预算或自选重试规则。业务预算耗尽、Agent 超时或答案格式错误记作该 Trial 失败。平台故障按计划限定次数重试，耗尽后标记 `infra_error`，整次正式成绩不可发布。取消或缺失也阻断正式准入。

## 5. 架构与部署

Compose 使用一个应用容器，由 FastAPI 同源托管 React 和 CLI wheel。执行、评分、导出和内置 MLflow 保留独立进程，队列、权威评分和证据引用由评测数据库管理。认证执行沿用独立的隔离环境。

```mermaid
%%{init: {"theme":"base","look":"classic","themeCSS":".node, .cluster { filter: none !important; } .node rect, .cluster rect { filter: none !important; }","themeVariables":{"background":"#FAFAF7","primaryColor":"#FAFAF7","primaryTextColor":"#4A4338","primaryBorderColor":"#4A4338","lineColor":"#4A4338","clusterBkg":"#FAFAF7","clusterBorder":"#4A4338"}}}%%
flowchart TB
    CLI["Python CLI"] --> API["Python API"]
    WEB["TypeScript Web"] --> API
    API --> DB["PostgreSQL<br/>Plans · Queue · Scores"]
    DB --> W["Evaluation Worker"]
    subgraph AG["Agent under test"]
        direction LR
        M["Model"]
        subgraph H["Harness"]
            direction TB
            LOOP["Agent Loop"]
            SK["Skill"]
            KB["Knowledge"]
            LOOP -.-> SK
            LOOP -.-> KB
        end
        LOOP --> M
    end
    W <-->|Task and Answer| AG
    W --> V["Trusted Verifier"]
    G["Private Golden"] --> V
    V -->|Assessment| DB
    W -->|Artifacts| A["Artifact Store"]
    W -->|Redacted Trace| T["MLflow"]
    classDef focus fill:#FAFAF7,stroke:#C45A20,color:#4A4338,stroke-width:2px
    class M,LOOP,V focus
    style SK fill:#FAFAF7,stroke:#4A4338,stroke-dasharray:5 4
    style KB fill:#FAFAF7,stroke:#4A4338,stroke-dasharray:5 4
```

*图 1。控制面固定评测条件，Worker 独立运行 Model + Harness，Verifier 用私有资料核验答案。虚线框表示 Harness 内可选组件。MLflow 接收脱敏追踪，正式成绩保存在 PostgreSQL。*

| 边界 | 建议落点 |
|---|---|
| Core | 纯 Python 协议、配置解析、计划与评分规则。CLI、Server、Worker 共享协议包。Core 无 FastAPI、MLflow、数据库或 Harness 执行依赖。 |
| Server | Python 3.12、FastAPI、Pydantic v2。持有鉴权、版本注册、计划、证据提交、审核与榜单读模型。SQLAlchemy 2 / Alembic 管 PostgreSQL 迁移。 |
| CLI | 通过 `uvx` 运行 wheel 内的 `bench_cli.cli`。核心实现使用 argparse 和 urllib。`eval --execute` 调用本地或托管运行器，依赖按部署路径安装。支持独立分发 wheel 和离线 wheelhouse。 |
| Worker | 与 Server 共仓库、独立进程和身份。首期用 PostgreSQL 作业表领任务，评测运行与评分使用不同任务类型和权限，受控 Agent 进程与评分进程隔离。外部 Harness 通过已注册的 subprocess、HTTP 或容器适配器接入，按配置声明输出和资源限额。 |
| Web | React + TypeScript + Vite。通过 FastAPI 生成的 OpenAPI 构建 TS SDK，CI 固定 operation ID、检测破坏性变更及生成差异。前端通过 Server 获取报告和授权 trace 引用。 |
| 存储 | PostgreSQL 保存计划、索引、权威分数与审计。本地预览可用 SQLite。当前封存产物位于共享文件卷，按租户和 SHA-256 寻址。MLflow 用于实验检索和排错。 |

将 Evaluation 和作业写入同一事务。Worker 领取时写入租约、心跳与递增 fencing token，失租后可回收。只有当前 token 能提交终态，过期 Worker 无法覆盖结果。以数据库唯一键去重 Trial 终态与 Assessment，产物先按摘要保存并校验，再事务写引用。重领任务不承诺外部模型调用 exactly once，记录重复调用消耗，按计划判断是否还能发布。取消先记 `cancel_requested`，停止领取后续 Trial，终止或回收运行中的进程。租约、队列时延、失败率和导出积压单独监控。积压或隔离需求超过数据库作业表能力时再评估专用调度。

## 6. 数据模型与状态

| 对象 | 主键与约束 |
|---|---|
| `DatasetVersion / Task` | ID 与版本唯一键。冻结行及内容哈希不可变，退役记审计事件。 |
| `AgentConfig / EvaluationPlan` | 配置以 digest 去重，计划记录所有解析结果，隐藏计划只公开允许的元数据。 |
| `Evaluation / Trial` | Evaluation 指向计划与发起者。Trial 唯一键为 evaluation + task + repeat。每个 attempt 有独立状态、终态原因、资源计量与 trace 引用。 |
| `Submission` | 独立 `submission_id`，保存提交者、来源、对应计划、不可变 manifest 与记录时间。受控执行由 Worker 生成关联提交，外部提交可关联预登记计划。 |
| `AssessmentSet / Assessment` | AssessmentSet 关联 submission 与 verifier digest/rules digest。逐题判定唯一键为 AssessmentSet + task + repeat。规则重评产生新集合与新审核绑定。 |
| `ReviewEvent / BoardEntry` | 审核事件包含 actor、时间、依据、决策与 AssessmentSet 引用。BoardEntry 指向选中的评分，按发布策略生成。 |
| `TraceRef` | 按 Trial、attempt 和来源绑定追踪 ID，保存导出状态、可见性、原始轨迹哈希与必要的映射版本。外部 trace ID 不作身份凭证。 |

- 执行 `queued → running → completed | failed`，活跃态可走 `cancel_requested → cancelled`。`completed` 表示运行收尾，Agent 答错仍可正常完成。
- 评分 `pending → scoring → scored | failed`。错误可在幂等约束下重试。Self-reported 走 `not_applicable`。
- 审核 `pending → verified | rejected`。复核、撤回通过新事件纠正。待审核或低等级新提交保留已有正式记录。

## 7. 产物提交与客观 Verifier

三种入口共享计划与判定逻辑。**Managed Run** 由平台执行并产生 bundle。**Artifact Submission** 由第三方上传答案，服务端独立验证。**Trace Submission** 在外部产物基础上加轨迹，用于诊断。

```text
config.json       resolved config and plan reference, without secrets
results.jsonl     one row per planned trial, with final output and provenance
manifest.json     bundle schema, plan ID, dataset digest, file paths/sizes/hashes
traces/           optional, ATIF or allowlisted native export
```

```json
{"task_id":"c1-l1-001","repeat_index":1,"execution_attempt":1,"status":"completed","output":{"answer":"B","citations":["doc-001#chunk-03"]},"metrics":{"input_tokens":1024,"output_tokens":256,"latency_ms":3200},"client_assessment":{"pass":true}}
```

上传先做体积、文件数、JSONL、版本、路径与内容摘要检查，再校验计划成员关系和 Trial 唯一性。外部束经鉴权以后先验再固化。unknown/duplicate Trial 拒收，缺失 Trial 按覆盖规则计入，外部自报 `infra_error` 无权重开预算。拒收或重试均不产生半成品榜单。`client_assessment`、外部引用和外部费用可留作诊断并标明来源。`difficulty`、`question_type` 从冻结数据反查。

Verifier 接口为 `verify(task, final_output, golden, rules) → assessment`。输入确定且规则有版本，输出 `score/pass/reason_code/rule_version/evidence_status`。默认客观规则在本地执行。公开集可选用 [DSPy 在线判分](website.md#公开题集在线判分)，此时仅由服务端将作答和评分所需字段交给裁判，证据与引用继续独立校验。执行进程提交评分产物，可信评分进程按计划隔离读取 Golden。首期 reason code 例如 `MATCH`、`WRONG_ANSWER`、`INVALID_FORMAT`、`INVALID_CITATION`，判分与证据分别有结果。

| 规则 | 判定 |
|---|---|
| `exact_match / alias_match` | 单选、布尔、事实短答走题型约定的解析与规范化。固定 Unicode、空白、大小写处理，别名必须来自冻结白名单。 |
| `set_match` | 多选对规范化后的集合做相等判定。非法选项或重复项按题型规则拒收，部分计分需要单独规则版本。 |
| `numeric_match` | 用十进制定点或 Decimal，冻结单位换算和绝对/相对容差，拒绝 NaN/无穷，按 `abs(actual-expected) ≤ max(abs_tol, rel_tol × abs(expected))`。 |
| `schema_match` | Schema 校验仅负责结构，关键字段继续走各自的值匹配。 |
| `evidence_match` | 对 citation ID 检查冻结语料快照、可解析性及参考证据范围。实测检索命中还需受控检索 span 或日志。外部引用只生成 citation 指标，缺轨迹的 retrieval_hit 为未知。 |

主分数示例为 `passed_trials / expected_trials`，覆盖率为 `submitted_unique_expected_trials / expected_trials`，均返回分子分母与 Trial 终态分布。100 个 Trial 只交 60 个正确答案时，覆盖率 60%，实验准确率最多 60%，并标记不完整。返回 `verifier_error` 和 `infra_error` 的次数，保留失败原因，可发布资格另判。答案正确率、citation 命中率与检索命中率各自报告。检索命中按有可验证检索观测的 Trial 作分母，同时暴露可观测覆盖率。

## 8. 可信等级、榜单与访问控制

| 等级 | 可证明内容 | 展示 |
|---|---|---|
| `self_reported` | 已接收结构合法的客户端声明。 | 参考区，管理员核实状态单列。 |
| `server_verified` | Verifier 对已上传产物独立打分，执行身份仍来自提报。 | 可作为产物结果展示。 |
| `managed` | 平台确认执行配置、环境、产物与轨迹来源。 | 受控实验区，区分是否完成独立评分。 |
| `certified` | Managed + 已冻结的隐藏集和规则 + 可固定的组合及环境 + 完整覆盖和可信评分。 | 绑定当前评分版本的审核通过后可进入正式榜单。 |

Server 根据来源与证据计算等级，调用方无权写入。审核是发布决策，外部 trace 与人工核实均不能补齐执行来源。正式分组键至少包括 track、数据集 digest、任务清单 digest、Profile version、重复策略、预算/环境协议与 Verifier 版本。首期每个组按完整 `agent_config_id` 展示最近一次满足所有条件且通过审核的提交，按准确率降序，持平同名次，稳定 ID 用于分页。保留历史，刷新可重建。成本、延迟可筛选，按可比口径展示。

Scoped 权限建议为 `dataset:read/publish`、`eval:run/read`、`submission:write/review`、`trace:read` 与隔离的 Worker/Verifier 服务身份。对租户、资源所有者及隐藏数据二次鉴权。受控 Harness 进程仅取得本题输入、允许的技能与知识资源，以及执行所需最小权限。所有公开面排除秘密与 Golden，过滤连带载荷和日志。审核和数据集发布记录操作者与变更。重复请求、导入失败与隐藏数据访问进入结构化审计。

## 9. 追踪、重新评分与对比

- MLflow 评分 Experiment 按评测条件分组，每个公开 `AssessmentSet` 对应一个评分 Run，名称以 Submission ID 开头。一次 Trial attempt 可对应一个根 Trace，保留任务 ID、轮次和 attempt。审核通过的公开客户端 Trace 可导入已采集的可见输入输出；受控 Worker 导出脱敏步骤和获准的评分反馈。 [管理员查找和对比](website.md#mlflow-评分与追踪)
- Artifact Store 留存按权限筛选的答卷、日志和轨迹原件。原生轨迹或 Harbor ATIF 映射步骤、事件和工具调用，缺字段保持缺失。写库后通过 outbox 异步导出 Run/Trace/Assessment，稳定导出键去重并用绑定记录管理重试。MLflow 故障时使用 `trace_pending/trace_failed`，评分继续。正式发布要求的可信执行证据来自权威记录，MLflow 导出单独恢复。
- 日志上传前按字段白名单截断与脱敏，隐藏题的题干、答案、检索原文与 Golden 只经授权访问。公开兜底只提供汇总。实施前验证目标 MLflow 版本的 Run/Trace 关联、Assessment 写入、幂等行为、存储和访问权限。
- `rescore` 用已封存的输出和新的获准 Verifier 评分，产生新 AssessmentSet。仅对规则所需的原始证据齐全的记录开放。保留原评分与审核关系，新评分须单独履行发布条件。
- `compare` 输出样本数、覆盖率、paired delta、答对变答错/答错变答对、p50/p95 延迟、token 与费用。费用包含可归于该 Evaluation 的重试，保留币种、计费表版本、估计/实测来源和观测覆盖率。`cost_per_success = total_cost / passed_trials`，分母为零或费用不可用时返回 `null` 与原因。只在相同计量范围和币种或明确汇率口径下做成本比较。

## 10. CLI

| 命令 | 行为 |
|---|---|
| `doctor` / `init-agent` | 检查服务、令牌、本机 Pi 和网关状态，根据实际版本生成 AgentConfig。 |
| `list` / `list --detail DATASET` / `download -d DATASET` | 查看冻结数据集、可执行的 Profile 组合和摘要。下载时校验 SHA-256。 |
| `eval -d DATASET --profile PROFILE` | 默认只预览。加 `--execute` 执行、提交并等待评分。默认本地执行，托管加 `--remote`。 |
| `eval --plan-file PLAN_FILE` / `bundle RESULTS --plan PLAN_FILE --out-dir DIR` | 冻结外部作答计划，打包外部逐题证据。 |
| `eval --bundle DIR [--execute]` | 默认本地校验。执行时上传并查分，默认由计划 ID 和清单摘要生成幂等键。 |
| `submission ID --section SECTION` | 用提交或托管执行 ID 查询状态、评分、授权轨迹或审核。默认返回汇总，支持 `--format md`。 |
| `leaderboard --dataset DATASET --profile PROFILE --top N` | 按固定评测条件查询榜单。 |
| `--experimental compare` / `--experimental admin` / `--experimental request` | 实验性入口。常规比较走管理员的 MLflow 原生 Compare。 |

```yaml
schema_version: agent_config/v2
model:
  name: example-model
  provider: internal
  snapshot: model-snapshot-001
  decoding: {temperature: 0}
harness:
  name: example-harness
  revision: harness-release-001
  adapter: subprocess
  settings: {max_steps: 3}
  skills:
    - {name: ascend-c, version: "2", digest: "<skill-sha256>"}
  knowledge:
    - name: cann-docs
      snapshot: corpus-003
      index_snapshot: index-006
      retrieval: {backend: weknora, top_k: 3}
```

CLI 默认在 stdout 写一个 JSON 对象，进度和诊断日志写 stderr。答错通过结果字段表达。默认 `eval` 请求无持久化的计划预览，`--execute` 才执行并提交。`submission ID --wait --timeout` 控制客户端等待，超时返回可继续查询的 ID。Agent 按错误码、`retryable` 和资源 ID 续接。配置和退出码见 [CLI 使用指南](cli.md)。

## 11. HTTP API

以下路由均以 `/api/v2` 为前缀。`GET` 返回 `200`，可分页清单使用不透明 `cursor` 与稳定排序，POST 的返回码在表中给出。资源按 scope 和所有权过滤。

| 方法及路径 | 输入与结果 |
|---|---|
| `GET /datasets`、`GET /datasets/{id}`、`GET /datasets/{id}/manifest`、`GET /datasets/{id}/tasks` | 目录、冻结元数据、授权 manifest/下载引用、允许查看的题目。 |
| `POST /datasets`、`POST /datasets/{id}/tasks/bulk`、`POST /datasets/{id}/publish` | 创建草稿 `201`，原子批量写 `200`，校验并冻结 `200`。写冻结版本返回 `409 DATASET_FROZEN`。 |
| `POST /evaluations/plan` | 接收 dataset、profile、execution_mode、agent_config、允许的 filters。持久化冻结计划 `201`，带 `dry_run=true` 时无副作用且返回 `200`。 |
| `POST /evaluations`、`GET /evaluations/{id}`、`POST /evaluations/{id}/cancel` | 创建输入 `{"plan_id":"plan_001"}`，返回 `202`、`Location`、`evaluation_id`、`agent_config_id`、状态和 expected counts。查询状态，取消返回 `202` 或已经终态的 `200`。 |
| `GET /evaluations/{id}/results`、`GET /evaluations/{id}/trials`、`GET /evaluations/compare?base=…&candidate=…` | 返回评分、覆盖率、分组指标、失败原因与可比性差异。双方无权访问时不暴露结果。 |
| `POST /submission-uploads`、`POST /submissions/validate`、`POST /submissions` | 请求限时、限租户上传槽 `201`，按 `upload_id/manifest_digest/plan_id` 校验 `200`；创建提交并排评分 `202`。上传引用校验长度、摘要及所有者后转不可变存储。临时上传过期回收。 |
| `GET /submissions/{id}`、`GET /submissions/{id}/assessments`、`POST /submissions/{id}/review`、`POST /submissions/{id}/rescore` | 读取来源/状态与评分。审核请求 `decision/reason/assessment_set_id/review_revision`，并发修订冲突返回 `409`。重新评分提交 verifier version，返回 `202`。 |
| `GET /trials/{id}/trace`、`GET /agent-configs/{id}`、`GET /leaderboards`、`GET /leaderboards/{id}/entries` | 返回授权轨迹引用、脱敏配置及分区榜单。 |

```json
{"error":{"code":"DATASET_DIGEST_MISMATCH","message":"The bundle targets a different dataset snapshot.","retryable":false,"details":{"field":"dataset_digest"}},"request_id":"req_001"}
```

一次受控回归的请求示例。客户端以 `POST /evaluations/plan` 固定数据和配置，凭返回的 `plan_id` 创建 Evaluation，随后查询 `Location` 指向的状态资源。外部运行先注册 `execution_mode=external` 计划，绑定同一计划上传证据束。

```json
{"dataset":"knowledge@v0.1.1","profile":"regression","execution_mode":"managed","agent_config":{"schema_version":"agent_config/v2","model":{"name":"example-model","provider":"internal","snapshot":"model-snapshot-001"},"harness":{"name":"example-harness","revision":"harness-release-001","adapter":"subprocess","skills":[],"knowledge":[]}}}
```

```json
{"evaluation_id":"eval_001","agent_config_id":"cfg_001","plan_id":"plan_001","status":"queued","expected_tasks":100,"expected_trials":100}
```

认证失败 `401`、权限不足 `403`、资源不可见按策略 `404`，过大 `413`，格式或字段校验 `422`，资源冲突/摘要与冻结不匹配 `409`，配额和背压 `429`（含 `Retry-After`），临时故障 `503`。创建评测、提交、评分、发布等写请求使用 `Idempotency-Key`，作用域为租户、调用者、方法与资源。服务器在事务内关联请求摘要和持久化结果，同 key 同载荷返回原结果，载荷差异返回 `409 IDEMPOTENCY_CONFLICT`。保留时长必须覆盖客户端已公布的重试窗口。超出窗口可按已返回的 ID 查状态。相同 bundle 在不同真实实验中允许形成独立记录。

## 12. 迁移、发布和验收

| 阶段 | 交付与放行条件 |
|---|---|
| M0 核查 | 确认题库、冻结快照、鉴权、已有数据结构和调用方需求。 |
| M1 数据迁移 | 安装计划与评测存储、注册冻结数据集、归档现有结果及来源，并核对迁移前后的记录总数与摘要。 |
| M2 可信产物 | 部署 Dataset Registry、Evidence Bundle、Verifier 和独立 Worker，验证提交、评分、审核和榜单链路。 |
| M3 受控实验 | 联调 CLI、OpenAPI SDK、MLflow 脱敏导出和对比界面。先使用公开集，再验收隐藏集隔离、覆盖、预算和审计。 |
| M4 发布 | 完成容量验收、备份回放及服务恢复演练后发布。 |

**验收用例。**

1. 同一解析后配置哈希稳定。更换 Skill 或 Knowledge 生成新 ID，旧结果仍可查。固定计划重复运行生成独立 Evaluation。
2. 冻结发布后导入与覆盖请求无法修改已冻结字节。下载篡改可被摘要发现。体验题库覆盖不影响冻结集。
3. 100 个预期 Trial、60 个正确提交显示 60% 覆盖和 60% 实验准确率，无正式 entry。重复和未知任务被拒收。伪造 `pass/difficulty` 不影响独立评分。
4. 对客观题覆盖别名、单位、容差边界、重复多选、格式非法，以及答对但无证据、证据命中但答错。旧 bundle 重评保留旧结果。
5. 网络超时重复提交返回同一 ID。同 key 不同载荷冲突。模拟 Worker 崩溃、失租回收、取消、迟到终态及部分上传失败，结果保持单一权威记录。
6. 各等级严格按证据进入对应视图。调用方无法自行提高可信等级。待审核提交不会覆盖正式榜单，已审核提交继续引用对应评分版本。
7. 给定失败 Trial 可追查对应 attempt 和脱敏 span。MLflow 不可用时评分完成，恢复后补传。验证外部 trace 不抬升等级，隐藏 Golden 不出现在下载、stdout、API、Web 与 MLflow。
8. 在 Windows 和 Linux 验证 CLI 命令，完成 OpenAPI 接口检查、Worker 故障恢复、端到端对比及备份回放。

**当前交付范围。** 公开 Demo950 覆盖目录、冻结计划、证据上传、服务端评分、管理员审核和总榜。受控运行、隐藏集隔离、租约恢复和迁移由测试夹具覆盖。复测入口为 [CLI 测试](../tests/test_cli.py)、[后端测试](../website/backend/tests/) 和 [浏览器测试](../website/frontend/tests/)。

**待验收。** 正式冻结题库、固定模型快照、目标集群的容量和备份恢复、生产 HTTPS 上传及 MLflow 直接访问权限。在线裁判的重评沿用计划冻结的模型与协议，隐藏集禁止使用在线裁判。正式制品仓库及保留策略随目标环境确定。当前 Compose 的基础镜像和同步进程配置见 [服务部署](../docker/README.md)。

### 架构收敛复测

数据集服务由 `website/backend/app/dataset_service.py` 提供。路由负责 HTTP 参数与响应，评测服务、Worker 和其他路由直接调用服务层。业务模块的静态导入检查覆盖所有后端服务与 Worker，入口注册及 OpenAPI 导出可导入路由。

使用 cloc 2.06 对比 RFC 基线 `1e88d6e` 与本轮工作区，统计手写生产代码。排除测试、生成代码、第三方组件、数据、文档和锁文件。生产范围包括 `src`、后端 `app`、前端手写源码与 Docker 启动配置。

| 范围 | 基线有效行数 | 本轮有效行数 | 减少比例 |
|---|---:|---:|---:|
| `commands.py` | 1,041 | 812 | 22.00% |
| `commands.py` 与 `cli.py` 合计 | 1,114 | 890 | 20.11% |
| `src/bench_cli` 全目录 | 2,592 | 1,805 | 30.36% |
| 手写生产代码合计 | 15,603 | 15,532 | 0.46% |

本轮将重复的命令注册、参数、分页、结果查询、等待与错误输出合并。入口文件也承接了合并后的异常处理，合计统计包含这部分职责。文件和跨文件口径均达到 20% 净减量。

本轮本地回归通过 CLI 31 项、后端 SQLite 63 项、独立 PostgreSQL 评测 24 项，以及 OpenAPI 一致性和干净 wheel 的 uvx 入口检查。该记录覆盖服务层与 CLI 重构，整体发布仍按本节的端到端及运行恢复条件验收。

## 13. 输入与参考

- [Agent 评测指引](../website/frontend/public/AGENTS.md)
- Job/Trial 概念、隔离验证和轨迹适配的外部参考。[Harbor Core Concepts](https://docs.harborframework.com/core-concepts) · [Separate Verifier](https://docs.harborframework.com/tasks/separate-verifier) · [Loading Trajectories](https://docs.harborframework.com/jobs/loading-trajectories)
- 客观 Scorer、追踪和客户端生成的接口参考。[Inspect AI Scorers](https://inspect.aisi.org.uk/scorers.html) · [MLflow Tracing](https://mlflow.org/docs/latest/genai/tracing/) · [FastAPI Generating SDKs](https://fastapi.tiangolo.com/advanced/generate-clients/) · [uv Using Tools](https://docs.astral.sh/uv/guides/tools/)
