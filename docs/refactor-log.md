# KB-Bench 重构日志

2026-12-27 更新 · `master` · [RFC 0002](rfc/0002-astra-simplify.md) · [合入复核](#acceptance-20261227) · [逐项记录](#第二阶段验收-2026-12-25) · [总跟踪 #12](https://github.com/yangjingo/kb-bench/issues/12)

<a name="acceptance-20261227"></a>

## 第二阶段合入复核（2026-12-27）

**External Only 已合入，发布验收仍在进行。** [PR #13](https://github.com/yangjingo/kb-bench/pull/13) 的分支末次提交 [7490100](https://github.com/yangjingo/kb-bench/commit/7490100261c81a0d3badc31765c67d097d64d239) 与合并提交 [7329bd9](https://github.com/yangjingo/kb-bench/commit/7329bd9b54f38ea21d052da05847eedea79eff81) 的文件树相同。总跟踪勾选 11/14。任务 12 的代码已删除旧执行器，现场检查 G 仍缺记录。任务 13、14 需在同一候选版本完成验收。

[后端、CLI、E2E、契约及容器检查](https://github.com/yangjingo/kb-bench/actions/runs/52103535698) 和 [界面检查](https://github.com/yangjingo/kb-bench/actions/runs/52103535741) 合计 7/7 通过。Windows、Ubuntu 均跑通安装后 wheel 的普通答卷和 Terminal-v2 产物流程。本地后端全量测试 136 通过，1 跳过（真实 Judge 网关）。以下回归使用隔离数据库和本地 MLflow，权限拒绝与故障时序通过注入模拟。

### 03、08 修复与复验

| 任务 | 修复 | 复验结果 |
|---|---|---|
| 03 · Run 创建 | [0720577](https://github.com/yangjingo/kb-bench/commit/0720577ee9855f90db97318a025c648935346640)、[186572e](https://github.com/yangjingo/kb-bench/commit/186572e141121ffaab437e1d357637746b190cd6) 引入 owner、心跳和按键对账。[d3120e1](https://github.com/yangjingo/kb-bench/commit/d3120e18b3d953062e7ddd250e1602a53a7a41ea) 在发送前原子校验租约、写入 `pending_since`，明确拒绝才允许重新创建。 | [创建回归](https://github.com/yangjingo/kb-bench/blob/7329bd9b54f38ea21d052da05847eedea79eff81/website/backend/tests/test_mlflow_score_runs.py#L303-L437) 覆盖失租、超时、响应解析失败和本地回写失败。回写失败且查询暂不可见时保留原键，恢复后仅一个 Run。模拟 403 后恢复权限，重复提交仅创建一次。 |
| 08 · 发布队列 | 前两次修复区分退避与执行，保留活跃租约并续租。[353bfbb](https://github.com/yangjingo/kb-bench/commit/353bfbb4471259c6039bbb48b9b352ec232667e7) 在查重返回后、`start_trace` 前再校验租约。[7490100](https://github.com/yangjingo/kb-bench/commit/7490100261c81a0d3badc31765c67d097d64d239) 仅让旧消费者过期，消除测试中接管者意外失租。 | [发布回归](https://github.com/yangjingo/kb-bench/blob/7329bd9b54f38ea21d052da05847eedea79eff81/website/backend/tests/test_publication_queue.py#L380-L632) 覆盖手动补同步、超租期、部分发布及查重时接管。旧消费者不重发、不改写接管结果，同一 `kb_export_id` 只落一条 Trace。接管用例独立复跑 3 次均通过。 |

**复跑方式**　在已安装开发依赖的 `website/backend` 下执行 `python -m pytest -q tests/test_mlflow_score_runs.py tests/test_publication_queue.py`。远端结果不明时继续按原键对账，超时保留待处理状态。真实服务断网恢复仍由 [#14](https://github.com/yangjingo/kb-bench/issues/14) 验证。

### 规模复算

按 [RFC 0002 计数口径](rfc/0002-astra-simplify.md#计数与验收) 对比 [56926f8](https://github.com/yangjingo/kb-bench/commit/56926f8696948265cd7055d581639fbc90158483) 与 [7329bd9](https://github.com/yangjingo/kb-bench/commit/7329bd9b54f38ea21d052da05847eedea79eff81)，沿用历史审计的文件归类，包含 Dockerfile 变体。有效行扣除空行、纯注释和 Python 文档字符串。测试目录和三份生成文件单列。

| 范围 | 起点物理行 | 合入物理行 | 起点有效行 | 合入有效行 | 有效行变化 |
|---|---:|---:|---:|---:|---:|
| 后端 | 6,451 | 6,786 | 5,287 | 5,551 | +264 |
| 前端 | 4,711 | 4,725 | 4,375 | 4,387 | +12 |
| CLI | 1,226 | 1,226 | 1,053 | 1,053 | 0 |
| Harness | 1,352 | 754 | 1,097 | 578 | −519 |
| 共享核心 | 655 | 655 | 522 | 522 | 0 |
| 部署 | 298 | 298 | 232 | 232 | 0 |
| **生产合计** | **14,693** | **14,444** | **12,566** | **12,323** | **−243** |
| 测试 | 5,649 | 7,974 | 4,971 | 6,799 | +1,828 |
| 生成 | 3,087 | 3,087 | 2,505 | 2,505 | 0 |

生产文件从 117 个减至 112 个。Harness 删除 519 行，后端执行 Worker 减少 195 行，MLflow Run 与 Trace 两个模块合计增加 285 行。第二阶段生产净减 1.9%，相对最初 19,913 行累计减少 7,590 行（38.1%）。距离长期目标 8,000 行还有 4,323 行。根目录、后端和前端的依赖清单与锁文件均未变化。

### 剩余验收

- **12 / G**　[上轮复核](https://github.com/yangjingo/kb-bench/issues/12#issuecomment-8058928758) 提出的取消中作业、旧计划分类、已上传未提交记录及旧版预检方式仍需核实。执行器已移除，缺少移除前的现场排空证据。部署前在旧版核查并留存脱敏记录。
- **13**　[契约映射](../tests/perf/results/contract-map.json) 中的 837 是历史请求数。57 个保留操作与 10 个批准退役操作已映射，尚需补响应语义验证。[既有并发复测](../tests/perf/results/recheck-13-summary.json) 的 15 组结果中，最差 P95 增幅 4.0%、吞吐降幅 1.4%。题目列表历史降幅约 57%，低于 60% 目标。榜单需同机对照，并发分配峰值缺失。上述数据未在合并提交上重新测量。
- **14**　[本地恢复记录](../tests/perf/results/restore-drill.json) 中提交、评分、作业和产物均为 0 条。按 [现场验收 #14](https://github.com/yangjingo/kb-bench/issues/14) 补非空一致性副本、真实网关、真实 Harness、MLflow 联动与回滚。

<a name="第二阶段验收-2026-12-25"></a>

## 第二阶段验收（2026-12-25）

以下为 12 月 25 日的阶段记录。任务 01–11 已勾选，12–14 仅完成部分验证。合入后的结果与待办见[合入复核](#acceptance-20261227)。

| # | 任务 | 提交 | 结果 |
|---|---|---|---|
| <a name="swarm-01"></a>01 | 外部提交 E2E | `d7dc673` | ✅ 两类外部提交在干净 wheel + 隔离 SQLite + Score 环境跑通全链路；CI `e2e` Ubuntu/Windows 通过 |
| <a name="swarm-02"></a>02 | 升级检查只读清单 | `864f35d` | ✅ 8 类只读计数；逐表内容指纹；有积压/已排空/回滚三场景 |
| <a name="swarm-03"></a>03 | MLflow 写锁解耦 | `837b065` | ✅ `mlflow_run_claims` 选举；双消费者、租户隔离、崩溃查回、确定失败后释放，未知结果按键对账。见[合入复核](#acceptance-20261227) |
| <a name="swarm-04"></a>04 | 性能与 HTTP 基线 | `081f426` | ✅ 67 操作 = 57 kept + 10 退役 + 0 缺口；读路径 25 项 SQL≤3；72×240 soak |
| <a name="swarm-05"></a>05 | Playwright 独立 CI | `ac78bae` | ✅ `kb-bench-ui.yml`；webServer 隔离库 + seed；UI 套件通过 |
| <a name="swarm-06"></a>06 | 旧证据补封 | `41c61c1` | ✅ `seal_existing_evidence` 独立补封，不导入执行 Worker/Runner；6 项测试 |
| <a name="swarm-07"></a>07 | 统一证据校验 | `7d9327e` | ✅ 上传/封存/首评/重评各只解包 1 次；5 项异常与边界测试 |
| <a name="swarm-08"></a>08 | 持久发布队列 | `cdc2bca` | ✅ 自动导出、`publish_scores`、`--watch`、`--export-traces` 共用队列；断网/撤销/隐藏测试 |
| <a name="swarm-09"></a>09 | 后台审核与榜单 | `4d8c107` | ✅ 分组 SQL DISTINCT、entries 轻量列查询；审核修订冲突重试 UI 回归 |
| <a name="swarm-10"></a>10 | 体验场回退 | `3b0a32d` | ✅ 输入即预取会话分片；soak 增加 open 与纯 stop dispatch 度量 |
| <a name="swarm-11"></a>11 | 评分原子性 | `e14c66d` | ✅ 失租整事务回滚评分/审计/导出/状态；重试不重复版本或配额；审核前榜单仍指旧版 |
| <a name="swarm-12"></a>12 | 移除执行器 | `92a3eb6` | 🟡 本地完成，Worker 只留 score/export；删除 5 个执行专用 Harness 模块及执行测试；G 现场检查未做 |
| <a name="swarm-13"></a>13 | 契约与性能复测 | `c661d4e` | 🟡 操作映射无计划外缺口，200 档 1/8/32 并发 3×100 相对 04 最差 P95 +4.0%、吞吐 -1.4%；原始历史口径见下 |
| <a name="swarm-14"></a>14 | 恢复演练 | `21bd3f4` | ⚠️ 本地 SQLite 副本通过；CI runtime 容器检查通过；真实网关/生产副本阻塞 |

**验证。** 后端 `122 passed, 1 skipped`；根目录 CLI/Harness `37 passed, 23 subtests passed`；Playwright 49 项非 soak + 72×240 soak 通过；OpenAPI/SDK `--check`、contract-map 复跑通过。PR [#13](https://github.com/yangjingo/kb-bench/pull/13) 的 GitHub Actions 全部通过：`cli`/`e2e`（Ubuntu+Windows）、`contract`、`ui`、`runtime`（单容器、MLflow 认证、容器恢复）。本地无 Docker 命令，只对启动与运行时脚本做了 `bash -n`。

**性能。** 200 档固定夹具预热后每版 3 轮 × 100 次，1/8/32 并发下 15 个 P95 相对 04 最差 +4.0%，吞吐最差 -1.4%；榜单分组/明细在 8/32 并发 P95 降 33–48%、吞吐升 52–84%。1000 档任务 09 后的 1 轮×20 快速样本：groups P95 2730.8→214.6ms、alloc 6632→992KB；entries 623.8→505.1ms、alloc 7562→4738KB；SQL 仍 1/2/2/3/3。体验场主 JS（Playground 分片）gzip 5,705B，对 P0 前 37,243B 降 84.7%；soak 的 `main_js`（dist 最大块 index，60,880B）只作总体体积监控。

**未验证或未达标。**

- 任务 12/G：无生产访问权限，旧执行/认证队列排空、v1 待审清零、仓外脚本清单与同一时间点快照待现场检查。
- 任务 13 原始历史基线：待审 P95 约 -92% 通过；题目列表约 -57% 未达 ≥60%；榜单分组/明细当前机器数值高于原始历史数值，跨环境不可比，不标通过。并发脚本未量分配峰值（仅 1000 档串行快速样本对 04 未增）。规模已在 12 月 27 日复算。
- 任务 14：真实 Verify LM 网关、MLflow 真服务联动、生产一致性副本上的账号/令牌/旧题包/授权 Trace 完整访问、生产进程退出与回滚未验证；CI runtime 不能替代真实网关与生产快照演练。

### 关键实现（06–14）

- **06** `archive_managed_run`/`_ordered_trials`/`_managed_submission` 移入 `seal_existing_evidence`；Score Worker 空闲期调用 `backfill_missing_seals`，坏输入逐条保存点回滚，取消/旧检索计划跳过。
- **07** `verify_bundle` 的 `VerifiedBundle` 在一次验证中复用；计数测试确认三类证据在 validate/submit/首评/重评各解包一次。
- **08** `publish_scores`、`synchronize_scores`、`export_traces_now` 统一投递持久队列并走 `run_publication_once`；手动补同步唤醒同提交积压作业，失租 fence 不写终态。
- **09** 榜单分组 `_board_groups` 用 SQL DISTINCT 只取身份字段；entries 轻量列查询并按签名缓存 board_id；UI 审核冲突刷新重试回归。
- **10** 输入框首次有内容时预取 `PlaygroundConversation`；soak 记录 open/stop_response/页内 stop_dispatch，停止后旧片段零污染。
- **11** 验证 `_commit_score` 的评分版本、审计、`score_export`、终态同事务；显式重评第 2 版，审核绑定与榜单仍指旧版。
- **12** Worker choices 只留 `score`/`export`；删除 `src/harness/{evaluation,certified_runner,subprocess_runner,pi,runner_io}.py` 与旧执行测试；保留旧作业类型、历史读取与体验场共用模块。
- **13** 新增 `tests/perf/recheck_concurrency.py` 与结果 `tests/perf/results/recheck-13-summary.json`；04/当前同脚本同机交错重跑。
- **14** 新增 `tests/perf/restore_drill_local.py`：SQLite 在线备份副本 integrity_check、计数/摘要一致、只读 API 200。

<a name="决策与范围"></a>

## 决策与范围

| 范围 | 处理方式 |
|---|---|
| 已确定 · F17、F18、F19、F21 的正式执行部分 | 关闭本地自动运行和服务端托管执行；排空后移除相应执行器及专用依赖，保留历史读取和进程工具的其他调用方 |
| 保留 · F20、F25、F26、F28 | 保留外部提交 CLI、普通答卷与产物评分、授权明细、v2 分组榜；用户无需安装平台指定 Agent |
| 本轮保留 | 数据集管理、Verify LM、令牌、审核、历史查询与 MLflow；旧托管记录保留原始来源，未确认的候选项不随执行器下线 |

| 选择 | 本轮范围 | 验收重点 |
|---|---|---|
| D1-A · F02 | 保留真实 CLI 体验场，独立于正式评测 | 探测、流式输出、工具事件、停止与重试可用，结果不入榜 |
| D2-B · F13 | 保留查分与 MLflow 手动比较，取消新评测自动回归门禁 | 旧 CI 移除 `--baseline` 和 `--fail-on-regression` |
| D3-A · F01、F03、F04、F11、F12 | 直接退役旧写入、模拟问答、竞技、投票和兼容命令 | 历史榜只读，v2 证据提交及审核继续工作 |
| D4-B · 规模 | 8,000 个生产有效行为长期目标 | 首版以评测闭环、历史数据可读、性能和恢复为准，单列代码变化 |

**升级顺序。** 旧版记录在途任务/未结直报/有效计划/未完成上传并排空或取消托管任务，备份数据库、证据和 MLflow → 同步升级 API、CLI wheel、提交指南与前端，旧参数直接失败，未到期历史 local 计划按原约定补交 → 无执行积压后仅启动评分与导出 Worker，核对历史报告、租户权限、上传重试、重评和手动比较；故障时先核对增量写入，再依据一致性快照回滚。

<a name="swarm-g"></a>

### G · 删除执行器前的现场检查

由 B 与部署负责人在 02 验收后独立进行；全程只记录脱敏计数，生产写操作、部署及流量切换另行安排。

- [ ] 给出来源环境、采集时间、旧版本和停收新任务的证据，识别仓外脚本、有效旧计划及未完成上传。
- [ ] 核实旧执行与认证队列均已终结，v1 待审直报为 0；仅发起取消不算完成。
- [ ] 确认存在可恢复的一致性副本，并在隔离环境验证旧版回退、历史读取及 v2 评分/导出在途任务的恢复方式。

### 第二阶段关闭条件

- [x] 两种外部提交均由安装后的 wheel 在无执行器环境完成评分、重评、审核与上榜。
- [ ] 旧任务处理完毕且历史补封独立可用；移除正式执行器，真实体验场通过验证。
- [x] MLflow 故障不阻塞业务写入，恢复后能够安全追补（自动化场景通过，真服务联动归入 14）。
- [ ] 13、14 对同一候选 SHA 出具通过报告，相关功能、性能和恢复缺口均已说明并处置。
- [ ] 更新 RFC 和重构日志，单列生产、测试、生成代码、依赖变化及未验证事项。

## 此前阶段

**External Only 切换（2026-12-23）。** 基线 `0bae054`，实现提交 [`5c01477`](https://github.com/yangjingo/kb-bench/commit/5c01477b000ae49b0ff7c897c123f2a953d6a672)。新计划固定 `external`，CLI 冻结/打包/上传/查分，服务端只排评分与导出作业；10 个 v1 写操作退役，历史读取、v2 审核、数据集管理和真实体验场保留。尚未部署生产。12-23 回归：后端 108、CLI/Harness 43、Playwright 48 项通过，跳过 1 项真实网关测试；外部提交 E2E 与 Terminal-v2 全链路通过。

| 阶段 | 主要改动 | 生产有效行 | 净减 |
|---|---|---:|---:|
| 基线 `a9f1d6e` | 固定统计范围和原有行为 | 19,913 | — |
| 移除平台知识库检索 | 本地索引、WeKnora、知识库 MCP、检索工具和上下文注入 | 18,776 | 1,137 |
| 前端 P0–P2 | 目录、榜单、审核、输入框、会话、工具消息、流式更新与样式 | 14,446 | 4,330 |
| 全工程重构 | 查询/前端请求/分页、CLI 执行、证据读取与评分写入、按需加载 Verify LM | 13,727 | 719 |
| 仅外部提交 | 移除 CLI 运行器、旧写入及竞技功能，停止新建托管运行 | 12,566 | 1,161 |
| 第二阶段合入 `7329bd9` | 正式执行器退场，统一持久发布队列并补齐并发恢复 | **12,323** | **243** |

12-16 基线：生产有效行 13,727（后端 5,778、前端 4,460、CLI 1,637、Harness 1,097、共享核心 522、部署 233；测试 5,194、生成 2,505 单列）；后端 98、安装后 CLI/Harness 44、浏览器 49 项通过；67 个 HTTP 操作与 837 次请求一致。原始性能、交互回放与逐文件审计数据在 `9d6eea2` 的 `docs/audits/2026-12-16/` 及 `tests/perf/fixtures/read-8k-base.csv`，不再在本文重复抄录。

## 历史资料

12-16 的 28 项候选取舍清单、五种组合测算、第一阶段六批计划与 01–14 的详细验收清单保存在提交 `9d6eea2` 的 `docs/refactor-log.md`；本轮验收标准以 [RFC 0002](rfc/0002-astra-simplify.md) 与 [Issue #12](https://github.com/yangjingo/kb-bench/issues/12) 为准。审计清单可用 `git ls-tree -r --name-only 9d6eea2 -- docs/audits/2026-12-16` 查看。
