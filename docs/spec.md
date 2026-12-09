# KB-Bench 技术规格

| 项目 | 内容 |
|---|---|
| 状态 | v2 设计提案，2026-12-09 |
| 评审对象 | KB-Bench 开发、评测、平台与运维团队 |
| 首期交付 | Knowledge track 的发现、执行、证据提交、可信评分、对比与榜单 |
| 资料边界 | 已读取前序聊天的全部可取回文本和用户贴出的 CLI SKILL。原始架构图只有附件占位。未访问内网 CodeHub 源码，未调用现网 API。除 §2 的文档现状外，本文中的接口、Schema、例值和实现细节均为提案。 |

## 1. 目标与范围

KB-Bench 要回答三件事。更换 Model 或 Harness 配置后，能力变化多少，哪些变化可能归因于该配置，完成同一组任务多花了多少时间、token 和费用。AgentConfig 是实验对象，冻结的 Evaluation Plan 是实验条件，Assessment 是可审计的评分结果，榜单是这些记录的派生读模型。

首期实现 Knowledge 的客观题与证据核验。Coding 与算子评测共享 Task、Trial、Artifact、Verifier 契约，后续增加分别基于测试与硬件环境的适配器。不同 track 各自冻结口径。开放式语义裁判、MCP、任意用户提供的可执行评分器、跨 track 总分暂不属于首期。正式档的隐藏集准入单独验收，先跑通公开集闭环。

## 2. v1 现状与核查范围

| 来源 | 用户提供的 CLI SKILL 所述行为 |
|---|---|
| 分发 | `info` 默认读取 knowledge 最新冻结版，支持 `-d track@version` 或 JSONL 路径，列出 ACCEPTED/全部题量、分布、manifest SHA-256、Git remote 及下载方式。`download --repo … --dir … --full` 默认浅克隆，目录存在时 pull。数据位于 `benchmark/<track>/versions/<ver>/evalset.jsonl`，包含题目、答案、证据。 |
| 安装 | `uv pip install -e .` 或仓库根 `.\kb-bench.cmd`。本地服务示例 `uvicorn app.main:app`，默认端口 8000。`--api` / `--token` 或 `KB_SITE_API` / `KB_API_TOKEN`。文档描述 `X-Api-Token` 及仅限本机开发的默认值。 |
| 题库 | `upload-questions` 默认过滤非 ACCEPTED，`merge` 按 ID 更新，`replace` 重导，`--dry-run` 预览。明确给出的路由为 `POST /api/v1/questions/bulk`，字段 `id/q/ref/level/type/domain/metric/evidence_text/evalset_version`。 |
| 执行 | `run -d … -a … --kb … -m …` 支持内置 Agent 与 CLI Harness，知识后端例为 `local/weknora/none`。产出 `config.json`、`results.jsonl` 与报告，文档描述 `--use-cache` 续跑。 |
| 结果 | `validate` 校验唯一 ID、布尔 `pass`，可选对照数据集。兼容 `metrics.pass`，以及可选 `retrieval_hit/difficulty/question_type`。`submit` 可从同目录配置补数据集，发送逐题指标及数据集文件 SHA-256。网站按逐题声明重算汇总。外部框架可提交同样格式。 |
| 核实 | 文档描述 `model × harness` 为覆盖键，常规重复提交后回到 `pending`，已核实与待核实可见，`rejected` 隐藏，`admin list/review` 使用组合 ID。另有 `submit --verify` 可信通道。文档提到 24 小时内可覆盖，须核对精确语义。 |

v1 待查项包括真实 CLI flags 和退出行为、`validate/submit/admin` 的 HTTP 路径、状态码与请求响应、Token 实际权限、`--verify` 保护、覆盖窗口与并发行为、manifest 和提交文件各自的哈希口径、历史库结构、缺失可选字段时的分母、`--use-cache` 匹配规则。将真实客户端和抓取的脱敏 fixture 作为迁移测试基线。

## 3. 评测对象与计划身份

- **组合身份。** `AgentConfig = Model + Harness`。Model 固化 provider、名称、真实 snapshot 或解析策略、解码参数。Harness 固化发行版本与 commit 或镜像 digest、适配器版本、提示词摘要、工具与权限配置、执行策略。Skill 与 Knowledge 是 Harness 内可选组件。Skill 固化包版本与内容 digest。Knowledge 固化语料和索引快照、检索器配置、embedding/reranker 版本和 `top_k`。默认参数在创建计划前填充。
- **身份计算。** 对解析后的 `agent_config/v2` 结构按固定规范序列化再 SHA-256，保留有语义的列表顺序，只对定义为集合的字段排序。统一 Unicode 和数值表示规则，采用 canonical JSON（候选 RFC 8785）并在 CI 固定测试向量。身份哈希排除 Token、凭据引用、注释、显示标签、追踪目的地。将环境差异与凭据权限配置的有效策略版本写入计划，审计引用按权限可见。模型只有滚动别名时保存请求/响应标识与时间，标记 `floating`，首期无正式准入。
- **计划与运行。** `plan_id` 指向已固化的输入与期限。计划快照绑定 `dataset_digest`、有序任务清单、`profile/version`、预算与重试策略、重复轮数与种子、verifier/rules digest、执行环境和 `agent_config_id`。`evaluation_id` 每次实际创建独立分配。同一配置与计划可以重复执行。每个 `(evaluation_id, task_id, repeat_index)` 是一个计划 Trial，`execution_attempt` 是技术重试在同一 Trial 下的序号。重复轮次计入分母，重试轮次保留审计且只贡献一次判定。
- **控制变量。** Model × Harness 观察使用固定计划，并记录各 Harness 的有效配置。Skill 或 Knowledge 消融从同一配置派生，只改对应 Harness 字段。对比输出共同任务数、每题变化、百分点、成本和数据来源。存在条件差异时显示差异字段，跨计划分数用于浏览，正式排名与 paired delta 只使用匹配的评测条件。差异是归因线索，随机性或模型版本漂移仍需复测。

## 4. 数据、冻结与 Profile

| 资源 | 规则 |
|---|---|
| DatasetVersion | `track@version` 是稳定引用。`draft → frozen → retired`。草稿可批量导入，冻结前检查 schema、ID 唯一、题型与规则匹配、证据可解析和 accepted 集合。冻结事务唯一绑定 manifest digest，原版本字节保留，修题或更换 Golden 发行新版本。退役影响新计划准入，历史记录继续可查。 |
| DatasetManifest | `schema_version, track, version, source_revision, visibility, task_count, files[]`。`files[]` 固定相对路径、大小及原始字节 SHA-256。manifest digest 来自 canonical manifest，摘要字段自身排除。现有 v1 `evalset.jsonl` 文件摘要作为独立兼容字段保存。发布含权限拆分的内部 manifest，外发仅含授权文件的下载 manifest。 |
| Task | 主键 `(dataset_version_id, task_id)`。包含难度 L1–L5、题型、领域、策略标签、题干、输出 Schema、公开的证据引用规则、关联评分规则。难度描述任务复杂度，首期可沿用现有标签。服务端按冻结条目聚合维度。 |
| Public / hidden | 开发集可按既有 CodeHub 方式分发含 Golden 的 JSONL。正式隐藏集的题干由受控 Trial 按需注入，Golden、评测规则私有参数和证据映射只交给可信 Verifier。隐藏集禁止复用已公开的同题与近重复题，发布前执行重叠审查。公开 API、题库、榜单、错误、trace 和下载均按可见性过滤。 |

| Profile | 冻结范围与预算 | 执行与反馈 |
|---|---|---|
| `smoke` | 固定小样本，短超时，部署版本配置题量 | 本地或受控执行，快速定位接入故障 |
| `capability` | 按题型、难度或领域过滤后冻结所选任务 | 支持调参实验，显示过滤条件 |
| `regression` | 预定义回归清单、基线、预算和门禁策略 | 产出配对比较，CI 门禁由显式 flag 启用 |
| `full` | 某开发集全部 ACCEPTED 题，固定重复与预算 | 受控实验和产物评测分层展示 |
| `certified` | 冻结隐藏集、独立运行环境、评分规则、次数、预算 | 仅受控执行，按权限返回汇总，完整覆盖与审核后进入正式榜单 |

计划在提交前计算任务数、Trial 数、并发/超时和 token 或费用上限，未提供估价时返回未知及原因。`certified` 禁止客户端过滤、跳题、调预算或自选重试规则。业务预算耗尽、Agent 超时或答案格式错误记作该 Trial 失败。平台故障按计划限定次数重试，耗尽后标记 `infra_error`，整次正式成绩不可发布。取消或缺失也阻断正式准入。

## 5. 架构与部署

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
| CLI | Typer、Rich、HTTPX。基础安装覆盖发现、校验、提交和结果查询。`run` 本地模式调用单独安装的 runner，重依赖按需装。内部包索引与离线 wheelhouse 为首期分发方案，兼容既有 Windows 启动器。 |
| Worker | 与 Server 共仓库、独立进程和身份。首期用 PostgreSQL 作业表领任务，评测运行与评分使用不同任务类型和权限，受控 Agent 进程与评分进程隔离。外部 Harness 通过已注册的 subprocess、HTTP 或容器适配器接入，按配置声明输出和资源限额。 |
| Web | React + TypeScript + Vite。通过 FastAPI 生成的 OpenAPI 构建 TS SDK，CI 固定 operation ID、检测破坏性变更及生成差异。前端通过 Server 获取报告和授权 trace 引用。 |
| 存储 | PostgreSQL 保存计划、索引、权威分数与审计。对象存储保存受权限控制的不可变产物。MLflow 用于实验检索和排错。Harbor 作为后续执行适配器候选。 |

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
- 审核 `pending → verified | rejected`。复核、撤回通过新事件纠正。待审核或低等级新提交保留已有正式记录。v1 兼容视图单独按 v1 语义处理。

## 7. 产物提交与客观 Verifier

三种入口共享计划与判定逻辑。**Managed Run** 由平台执行并产生 bundle。**Artifact Submission** 由第三方上传答案，服务端独立验证。**Trace Submission** 在外部产物基础上加轨迹，用于诊断。历史 metrics-only 通过 v1 适配层接入。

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

Verifier 接口为 `verify(task, final_output, golden, rules) → assessment`。输入确定且规则有版本，输出 `score/pass/reason_code/rule_version/evidence_status`。Verifier 无模型调用、无外网、无 Harness 私有状态。执行进程提交评分产物，可信评分进程按计划隔离读取 Golden。首期 reason code 例如 `MATCH`、`WRONG_ANSWER`、`INVALID_FORMAT`、`INVALID_CITATION`，判分与证据分别有结果。

| 规则 | 判定 |
|---|---|
| `exact_match / alias_match` | 单选、布尔、事实短答走题型约定的解析与规范化。固定 Unicode、空白、大小写处理，别名必须来自冻结白名单。 |
| `set_match` | 多选对规范化后的集合做相等判定。非法选项或重复项按题型规则拒收，部分计分需要单独规则版本。 |
| `numeric_match` | 用十进制定点或 Decimal，冻结单位换算和绝对/相对容差，拒绝 NaN/无穷，按 `abs(actual-expected) ≤ max(abs_tol, rel_tol × abs(expected))`。 |
| `schema_match` | Schema 校验仅负责结构，关键字段继续走各自的值匹配。 |
| `evidence_match` | 对 citation ID 检查冻结语料快照、可解析性及参考证据范围。实测检索命中还需受控检索 span 或日志。外部引用只生成 citation 指标，缺轨迹的 retrieval_hit 为未知。 |

主分数示例为 `passed_trials / expected_trials`，覆盖率为 `submitted_unique_expected_trials / expected_trials`，均返回分子分母与 Trial 终态分布。100 个 Trial 只交 60 个正确答案时，覆盖率 60%，实验准确率最多 60%，并标记不完整。返回 `verifier_error` 和 `infra_error` 的次数，保留失败原因，可发布资格另判。答案正确率、citation 命中率与检索命中率各自报告。检索命中按有可验证检索观测的 Trial 作分母，同时暴露可观测覆盖率。历史 v1 指标保持自己的命名空间。

## 8. 可信等级、榜单与访问控制

| 等级 | 可证明内容 | 展示 |
|---|---|---|
| `self_reported` | 已接收结构合法的客户端声明。 | v1 或参考区，管理员核实状态单列。 |
| `server_verified` | Verifier 对已上传产物独立打分，执行身份仍来自提报。 | 可作为产物结果展示。 |
| `managed` | 平台确认执行配置、环境、产物与轨迹来源。 | 受控实验区，区分是否完成独立评分。 |
| `certified` | Managed + 已冻结的隐藏集和规则 + 可固定的组合及环境 + 完整覆盖和可信评分。 | 绑定当前评分版本的审核通过后可进入正式榜单。 |

Server 根据来源与证据计算等级，调用方无权写入。审核是发布决策，外部 trace 与人工核实均不能补齐执行来源。正式分组键至少包括 track、数据集 digest、任务清单 digest、Profile version、重复策略、预算/环境协议与 Verifier 版本。首期每个组按完整 `agent_config_id` 展示最近一次满足所有条件且通过审核的提交，按准确率降序，持平同名次，稳定 ID 用于分页。保留历史，刷新可重建。成本、延迟可筛选，按可比口径展示。

Scoped 权限建议为 `dataset:read/publish`、`eval:run/read`、`submission:write/review`、`trace:read` 与隔离的 Worker/Verifier 服务身份。对租户、资源所有者及隐藏数据二次鉴权。受控 Harness 进程仅取得本题输入、允许的技能与知识资源，以及执行所需最小权限。所有公开面排除秘密与 Golden，过滤连带载荷和日志。审核和数据集发布记录操作者与变更。重复请求、导入失败与隐藏数据访问进入结构化审计。

## 9. 追踪、重新评分与对比

- 一个 track 或项目对应 MLflow Experiment，一次固定组合的 Evaluation 对应一个 Run。一次 Trial 执行 attempt 对应一个根 Trace，记录 `evaluation_id/task_id/repeat_index/execution_attempt`。Span 捕获 Skill 加载、检索、模型请求和工具执行。可信评分可将非敏感 reason code 和已批准的分数同步为 Assessment，经权限审核才开放。
- Artifact Store 留存按权限筛选的答卷、日志和轨迹原件。原生轨迹或 Harbor ATIF 映射步骤、事件和工具调用，缺字段保持缺失。写库后通过 outbox 异步导出 Run/Trace/Assessment，稳定导出键去重并用绑定记录管理重试。MLflow 故障时使用 `trace_pending/trace_failed`，评分继续。正式发布要求的可信执行证据来自权威记录，MLflow 导出单独恢复。
- 日志上传前按字段白名单截断与脱敏，隐藏题的题干、答案、检索原文与 Golden 只经授权访问。公开兜底只提供汇总。实施前验证目标 MLflow 版本的 Run/Trace 关联、Assessment 写入、幂等行为、存储和访问权限。
- `rescore` 用已封存的输出和新的获准 Verifier 评分，产生新 AssessmentSet。仅对规则所需的原始证据齐全的记录开放。保留原评分与审核关系，新评分须单独履行发布条件。
- `compare` 输出样本数、覆盖率、paired delta、答对变答错/答错变答对、p50/p95 延迟、token 与费用。费用包含可归于该 Evaluation 的重试，保留币种、计费表版本、估计/实测来源和观测覆盖率。`cost_per_success = total_cost / passed_trials`，分母为零或费用不可用时返回 `null` 与原因。只在相同计量范围和币种或明确汇率口径下做成本比较。

## 10. CLI v2 提案

| 命令 | 行为 |
|---|---|
| `list` / `info -d DATASET` / `download -d DATASET` | 枚举、展示冻结快照、下载并验哈希。无 `-d` 的默认数据集先解析到具体冻结版本。直接路径仅走本地开发模式。旧 Git clone/pull 路径保留。 |
| `plan -c agent.yaml -d DATASET --profile PROFILE` | 解析默认配置、预算、版本与任务范围。显示 `plan_id` 和过期时间。隐藏计划隐藏任务明细。`--dry-run` 仅预览，省略 `plan_id`。 |
| `run --plan PLAN --remote [--wait]` | 创建异步受控 Evaluation，立即返回 ID。`run -c ... --profile smoke` 允许直接规划后执行，开发 Profile 默认本地运行。`--local` 与 `--remote` 互斥，`certified` 只接受 `--remote`。旧参数形态沿用 v1。 |
| `validate FILE -d DATASET` / `validate BUNDLE --plan PLAN` | 分别校验历史 metrics 与证据束。可显式访问服务端校验授权与 plan，保留逐行结构化诊断。 |
| `submit BUNDLE --plan PLAN` | 准备上传、校验并提交异步评分。`submit FILE --model … --harness …` 保留 v1 路径。 |
| `status EVAL` / `results EVAL` / `trace EVAL --task ID` | 轮询、查看结构化汇总或失败样本、获取授权轨迹引用。`results --failed-only` 时只筛明细，汇总分母保持原计划。 |
| `compare BASE CANDIDATE` / `leaderboard --dataset DATASET --profile PROFILE` | 查询实验差异及分组榜单。 |
| `admin list --status pending` / `admin review SUB_ID verify --reason REASON` | 通过不可变提交 ID 审核。`reject` 同理。旧组合 ID 走兼容适配。 |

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
  adapter: subprocess/v1
  settings: {max_steps: 3}
  skills:
    - {name: ascend-c, version: "2", digest: "<skill-sha256>"}
  knowledge:
    - name: cann-docs
      snapshot: corpus-003
      index_snapshot: index-006
      retrieval: {backend: weknora, top_k: 3}
```

`--json` 每次在 stdout 写一个 JSON 对象，进度和诊断日志写 stderr。示例 `{"schema_version":"cli/v2","ok":true,"data":{"evaluation_id":"eval_001","status":"queued"}}`。常用退出码 `0` 成功、`2` 参数/格式、`3` 鉴权、`4` 资源不存在、`5` 冲突或不兼容、`6` 等待超时、`7` 服务不可用、`8` 已完成但运行失败或取消、`9` 显式 CI 门禁未通过。答错本身通过结果字段表达。超时返回可继续查询的 ID。`--dry-run` 不提交写请求或写入产物，`--wait --timeout` 控制客户端等待，服务端预算来自计划。Agent 自动化使用稳定错误码、`retryable` 与 ID 续接。`--api` 和环境变量沿用既有用法，凭据优先通过环境或配置的安全来源注入。MCP 可随后映射同一 API。

## 11. HTTP API v2 提案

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
{"dataset":"knowledge@v0.1.1","profile":"regression","execution_mode":"managed","agent_config":{"schema_version":"agent_config/v2","model":{"name":"example-model","provider":"internal","snapshot":"model-snapshot-001"},"harness":{"name":"example-harness","revision":"harness-release-001","adapter":"subprocess/v1","skills":[],"knowledge":[]}}}
```

```json
{"evaluation_id":"eval_001","agent_config_id":"cfg_001","plan_id":"plan_001","status":"queued","expected_tasks":100,"expected_trials":100}
```

认证失败 `401`、权限不足 `403`、资源不可见按策略 `404`，过大 `413`，格式或字段校验 `422`，资源冲突/摘要与冻结不匹配 `409`，配额和背压 `429`（含 `Retry-After`），临时故障 `503`。创建评测、提交、评分、发布等写请求使用 `Idempotency-Key`，作用域为租户、调用者、方法与资源。服务器在事务内关联请求摘要和持久化结果，同 key 同载荷返回原结果，载荷差异返回 `409 IDEMPOTENCY_CONFLICT`。保留时长必须覆盖客户端已公布的重试窗口。超出窗口可按已返回的 ID 查状态。相同 bundle 在不同真实实验中允许形成独立记录。

## 12. 迁移、发布和验收

| 阶段 | 交付与放行条件 |
|---|---|
| M0 核查 | 获取 CodeHub 和既有测试样例，冻结 v1 CLI、HTTP、榜单、鉴权的契约样本。核对 v1 venue 对应的题库数据与冻结目录、覆盖窗口及 `--verify` 的真实授权。 |
| M1 兼容层 | additive DB migration，回填 v1 现有记录并保留原 ID 与状态。适配 `/api/v1/questions/bulk` 到体验场投影。`merge/replace` 对投影按旧语义，冻结数据版本单独管理。旧 CLI 默认与 flags 沿用。历史 metrics-only 数据带 `self_reported` 来源。 |
| M2 可信产物 | 部署 Dataset Registry、Evidence bundle、Verifier 和独立 Worker。双读对照旧榜单。v1 的覆盖写入落在兼容投影，v2 历史按提交 ID 追加。v1 组合 ID 审核按请求所见 revision 原子匹配，遇新一轮提交时重新核对目标。 |
| M3 受控实验 | CLI v2、OpenAPI SDK、MLflow 脱敏导出和对比界面上线。先用公开集 smoke/full 跑通端到端。再验证隐藏集隔离、覆盖、预算、审计及正式榜单准入。 |
| M4 切换 | 基于 v1 客户端使用及契约测试结果安排退役。故障时按功能开关回切 v1 读取与投影，保留 v2 写入数据以便恢复。备份与回放先演练，v1 路由下线单独立项。 |

`--verify` 在 v1 兼容层识别并限制于核实身份。若现网令牌没有区分能力，先发行 scoped 管理凭据、核对脚本迁移并演练，再切换鉴权。明确记录日常提交继续走待审和旧客户端可能收到的权限错误。默认开发 token 只用于本机开发。兼容投影若同时需要写旧库，选择单一写源加事务 outbox，使用 revision 防止重放覆盖更新。

**验收用例。**

1. 同一解析后配置哈希稳定。更换 Skill 或 Knowledge 生成新 ID，旧结果仍可查。固定计划重复运行生成独立 Evaluation。
2. 冻结发布后导入与覆盖请求无法修改已冻结字节。下载篡改可被摘要发现。体验题库覆盖不影响冻结集。
3. 100 个预期 Trial、60 个正确提交显示 60% 覆盖和 60% 实验准确率，无正式 entry。重复和未知任务被拒收。伪造 `pass/difficulty` 不影响独立评分。
4. 对客观题覆盖别名、单位、容差边界、重复多选、格式非法，以及答对但无证据、证据命中但答错。旧 bundle 重评保留旧结果。
5. 网络超时重复提交返回同一 ID。同 key 不同载荷冲突。模拟 Worker 崩溃、失租回收、取消、迟到终态及部分上传失败，结果保持单一权威记录。
6. 各等级严格按证据进入对应视图。普通用户无法通过旧 `--verify` 或 v2 请求提高等级。旧待审覆盖不污染正式榜单，审核绑定的旧提交不会被换题或换分。
7. 给定失败 Trial 可追查对应 attempt 和脱敏 span。MLflow 不可用时评分完成，恢复后补传。验证外部 trace 不抬升等级，隐藏 Golden 不出现在下载、stdout、API、Web 与 MLflow。
8. 对真实 v1 客户端跑 info/download/upload/validate/submit/admin 功能回归。对 v2 跑 Windows 与 Linux CLI、OpenAPI 破坏性检查、Worker 故障恢复、端到端对比及 v1 读回切演练。

**实施前尚待确认。** CodeHub 实际模块结构、v1 API 和鉴权细节、内部包索引/镜像准入、Golden 数据拥有者、隐藏集可用性、受控执行环境、模型快照能力、MLflow 版本与授权映射、产物容量和保留周期、并发/配额目标及运营负责方。Profile 数值与首次发布条件应配置化并由目标数据及容量验证。本文没有运行这些验收用例。

## 13. 输入与参考

- 用户贴出的 `docs/skill/kb-bench-cli/SKILL.md` 和讨论中的架构边界。[KB-Bench 前序讨论](chatgpt-conversation://6b17fb92-8da4-83ee-bdfc-77d52668b3e8)
- Job/Trial 概念、隔离验证和轨迹适配的外部参考。[Harbor Core Concepts](https://docs.harborframework.com/core-concepts) · [Separate Verifier](https://docs.harborframework.com/tasks/separate-verifier) · [Loading Trajectories](https://docs.harborframework.com/jobs/loading-trajectories)
- 客观 Scorer、追踪和客户端生成的接口参考。[Inspect AI Scorers](https://inspect.aisi.org.uk/scorers.html) · [MLflow Tracing](https://mlflow.org/docs/latest/genai/tracing/) · [FastAPI Generating SDKs](https://fastapi.tiangolo.com/advanced/generate-clients/) · [uv Using Tools](https://docs.astral.sh/uv/guides/tools/)

