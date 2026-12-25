# RFC 0002 第二阶段推进进度记录

2026-12-25 · 分支 `refactor/astra-simplify` · 总跟踪 [Issue #12](https://github.com/yangjingo/kb-bench/issues/12)

## 总览：14/14 本地部分已提交；4 类真实环境项待验证

| # | 任务 | 状态 | 证据 |
|---|------|------|------|
| 01 | 外部提交 E2E 测试 | ✅ 已提交 `d7dc673` | tests/e2e 2 项通过；CI 独立 e2e job（Ubuntu+Windows） |
| 02 | 升级检查只读清单 | ✅ 已提交 `864f35d` | external_cutover_report 8 类计数；5 项迁移测试；逐表只读指纹；三场景演练 |
| 03 | MLflow 写锁解耦 | ✅ 已提交 `837b065` | mlflow_run_claims 选举；4 项并发测试；后端全量 117 通过 |
| 04 | 性能与 HTTP 基线 | ✅ 已提交 `081f426` | contract-map 67=57+10+0；read-paths 25 项基线 SQL≤3；72×240 回放通过 |
| 05 | Playwright 独立 CI | ✅ 已提交 `ac78bae` | kb-bench-ui.yml；webServer 隔离库 + seed；本地 UI 套件 49/49 |
| 06 | 旧证据补封 | ✅ 已提交 `41c61c1` | 补封逻辑移入 seal_existing_evidence；6 项测试；后端全量 123 passed, 1 skipped |
| 07 | 统一答卷与产物证据校验 | ✅ 已提交 `7d9327e` | 计数定位：上传/封存/首评/重评各只解包 1 次；5 项异常与边界测试 |
| 08 | 自动导出与手动补同步共用持久队列 | ✅ 已提交 `cdc2bca` | publish_scores / --watch / --export-traces 都投递并消费持久队列；3 项排队/撤销/隐藏测试 |
| 09 | 简化后台审核和榜单页面 | ✅ 已提交 `4d8c107` | 榜单分组改 SQL DISTINCT、entries 轻量列查询；1000 档 P95 groups 2731→215ms、entries 624→505ms；UI 冲突重试测试 |
| 10 | 修复体验场打开/停止回退 | ✅ 已提交 `3b0a32d` | 输入即预取会话分片：open P95 78→63ms；页内 stop dispatch P95 3.8→2.0ms；72×240 回放通过 |
| 11 | 评分提交原子性与重评一致性 | ✅ 已提交 `e14c66d` | `_commit_score` 失租整事务回滚审计/导出/状态；4 项失败注入测试 |
| 12 | 移除正式执行器 | ✅ 本地部分已提交 `92a3eb6` | Worker 仅 score/export；删除 5 个执行专用模块与执行测试；后端 122 passed、根测试 37 passed；CI runtime（Docker/健康检查）pass；G 现场检查待验证 |
| 13 | HTTP 契约与性能复测 | ✅ 已提交 `c661d4e` | contract-map 57+10+0；200 档 3 轮×100 次 1/8/32 并发 P95/吞吐全部在 04 的 5% 内；原始历史口径部分未达标，见下 |
| 14 | 真实网关/容器恢复演练 | ⚠️ 本地项已提交 `21bd3f4`，真实环境阻塞 | 本地 SQLite 副本演练通过；CI runtime（单容器/MLflow 认证/容器恢复）pass；真实 Gateway/生产副本/G 阻塞 |

## 已完成任务的验收证据

### 01 · 外部提交 E2E（d7dc673）
- 干净环境构建 wheel → 全新 venv 安装 → 真实 FastAPI + 隔离 SQLite + Score Worker，全程不导入仓库内 CLI 源码
- 普通答卷（demo950 30 题：28 对 1 错 1 漏交）与 Terminal-v2 产物（含 ARTIFACT_MISMATCH 格式错误）分别跑通预览→冻结→校验→上传→查分→重评→审核→查榜
- 幂等重试返回原 ID 且配额只扣一次；不同载荷 409 IDEMPOTENCY_CONFLICT；审核后重评不改已发布版本；执行作业数为 0

### 02 · 升级检查只读清单（864f35d）
- external_cutover_report：执行/认证队列、取消中、v1/v2 待审、有效旧计划、未完成上传、导出积压 8 类只读计数
- 阻塞条件保持：执行与认证队列未清零或 v1 待审非零；v2/评分/导出/旧计划/上传仅移交
- 测试：逐表内容指纹证明全程只读；有积压→阻止、已排空→通过、回滚后 v1→再拦截

### 03 · MLflow 写锁解耦（837b065）
- submission_run 原 BEGIN IMMEDIATE 内做 MLflow 查询/建 Run；新增 mlflow_run_claims 本地毫秒级选举
- 双消费者同一逻辑键只建一个 Run；租户键隔离；崩溃后按原键查回不重复创建；失败立即归还选举权

### 04 · 性能与 HTTP 基线
- contract_map.py：67 操作 = 57 kept + 10 已批准退役 + 0 计划外，837 请求基线对账
- read_paths_bench.py：20/200/1000 × base/mixed/multi-tenant，25 项测量，SQL≤3 硬门槛全过
- 基线要点：1000 档 entries P95 2730ms（热内点，任务 09/13 优化目标）；其余路径 P95 38–163ms
- playground-soak.spec.ts：72 次 × 240 片段，67s 完成；流渲染 P50 6ms/P95 9ms；首屏 8 请求/143ms；
  主 JS gzip 60,881B；回到底部 P50 628ms；停止 P50 82ms；12 次停止演练旧片段零污染

### 05 · Playwright 独立 CI
- kb-bench-ui.yml：Ubuntu + uv sync + 前端构建 + chromium + 全量 UI 测试（--workers=2）
- playwright.config.ts：自起 webServer 使用隔离临时 SQLite + seed.py 预置，消除共享库历史数据污染

### 06 · 旧证据补封（12-25）

- `seal_existing_evidence` 独立承载 `archive_managed_run`、`_ordered_trials`、`_managed_submission` 与
  `backfill_missing_seals`；不导入 `evaluation_worker` 或 `src.harness`，`python -m app.seal_existing_evidence --missing-seals` 可单独跑
- 补封按冻结计划 Trial 顺序、原大小上限与摘要规则生成证据；每条运行使用保存点，坏输入逐条告警不阻断，取消/旧检索计划跳过
- Score Worker 空闲期自动调用 `backfill_missing_seals`（执行 Worker 退场后仍保留）
- `test_evidence_backfill.py` 6 项：补封→评分→封存版本断言→零执行作业；幂等 + 取消跳过；顺序/摘要一致；坏输入隔离；旧检索计划跳过；导入隔离

### 07 · 统一答卷与产物证据校验（12-25）

- 用 ZipFile 打开计数定位：普通答卷、含 Trace 答卷、结构化产物在 validate / submit(封存) / 首评 / 重评四个边界都只解包 1 次，无重复逻辑可合并；跨边界均重新核对摘要，未改动生产代码
- `test_evidence_validation.py` 5 项：三类证据的逐边界解包计数；文件摘要不符、ZIP 重复路径、manifest 重复路径、重复/未知 Trial、manifest 与计划不符；缺交仍计入分母；自报分数被忽略；跨租户拒绝；公开访问和错误信息不泄露私有答案

### 08 · 自动导出与手动补同步共用持久队列（12-25）

- `publish_scores`、`synchronize_scores`（--watch）、`export_traces_now`（--export-traces）统一复用 `score_export` / `client_trace` / `run_event` 持久作业与 `run_publication_once` 消费入口，不再直接写 MLflow
- 手动补同步唤醒同一提交的积压作业（不改作业 id 与去重键）；队列新增 `exported_traces` 与 `publication` 回执，租约失配的消费者不能提交终态
- `recover_publication_jobs` 只为有裁判或带客户端 Trace 的已审核公开提交补 `client_trace`，已撤销、过期修订、隐藏题由消费者再次校验后跳过
- `test_publication_queue.py` 3 项：断网积压→恢复补同步→重复不增版本、撤销审核/隐藏计划不导出 Trace、--export-traces 走同一队列且要求当前审核

### 09 · 简化后台审核和榜单页面（12-25）

- `_board_candidates` 拆成 `_board_groups`（SQL `DISTINCT`，每行只 `json_extract` 榜单身份字段）与 entries 的轻量列查询；board_id 按榜单签名只算一次，不再为每个候选加载整份计划快照与 ORM 对象
- 1000 档 base（1 轮×20 样）：groups P95 2730.8→214.6ms（-92%）、alloc 6632→992KB；entries P95 623.8→505.1ms（-19%）、alloc 7562→4738KB；两条路径 SQL 仍为 2 条
- `ui.spec.ts` 新增审核修订冲突回归：第一次 409 后刷新列表，用最新 `assessment_set_id`/`review_revision` 重试成功；非 soak Playwright 49 项通过
- 首屏请求：同规格重跑 04 与当前均为 8 个请求（04 记录里的 6 是 heading 可见前的取样竞态，现已等 networkidle 再计数）

### 10 · 修复体验场打开/停止回退（12-25）

- 原因定位：首次发送才触发 `PlaygroundConversation` 懒加载，打开会话要等分片下载；04 的 `stop_ms` 从工具事件开始前计时，包含等待工具流的时间，并非纯停止响应
- 修复：输入框首次有内容时预取会话分片（`import("./PlaygroundConversation")`），不增加首屏请求；停止仍走 AbortController 同步响应
- 同规格回放 72×240（更新后的 spec 也回放了 04 代码）：open P50/P95 58/78→28/63ms；页内 stop dispatch P50/P95 2.0/3.8→1.8/2.0ms；stop_response 51/64→41/54ms；首屏均 8 请求；12 次停止旧片段零污染
- 前端体积口径：RFC 的「体验场主 JS」是 Playground 分片，当前 `Playground-*.js` gzip 5,705B，P0 前为 37,243B（-84.7%，达到 ≥25%）；soak 的 `main_js` 记录的是 dist 最大块 `index-*.js` 60,880B（04 为 60,881B），只作总体体积监控
- 原始 12-16 的 39.4→41.9ms / 4.8→5.2ms 为另一套取样口径，无法用当前脚本还原，标为未验证；以同脚本重跑的 04 数据为对照

### 11 · 评分提交原子性与重评一致性（12-25）

- 验证 `_commit_score` 在同一事务内写评分版本、审计与 `score_export` 作业并 `finish` 作业；失败注入 `finish` 返回 False 时评分版本、审计、导出作业、提交状态一并回滚，配额不多扣
- 同一作业租约过期重领后只生成 1 个评分版本/1 条审计/1 条导出任务；显式重评生成第 2 个版本，`reviewed_set_id` 与榜单仍指向旧审核版本
- 失租旧作业的 `finish` 被 fence 拒绝，不能写终态或覆盖新结果；问答与产物两种证据都通过
- `test_scoring_atomicity.py` 4 项；未修改生产代码（现有事务与 fence 实现已满足）

### 12 · 移除正式执行器并保留历史读取与体验场（12-25）

- 引用检查后删除 `src/harness/` 的 `evaluation.py`、`certified_runner.py`、`subprocess_runner.py`、`pi.py`、`runner_io.py`，以及 `tests/test_harness_process.py`
- `evaluation_worker.py` 删除 execute/certified 分支、Trial 执行/续租/取消处理与 `runner` 参数；`main` choices 只留 `score`/`export`，`run_once` 只认这两种；历史补封通过 `seal_existing_evidence` 保留
- 保留 `evaluation_queue` 中旧作业类型（升级检查/历史容量）、`runs_api` 旧请求幂等回放与取消、`src/harness` 体验场共用模块（cli_runner/probe/registry/paths/provider_config）
- 删除 13 个只经旧执行 Worker 构数据的后端测试和 3 个 Pi 执行器/runner 测试；`test_sqlite_upgrade_and_worker_restart` 改为断言 execute/certified 入口被拒
- 回归：后端 `122 passed, 1 skipped`；根目录 `37 passed, 23 subtests passed`；OpenAPI check 通过；GitHub Actions `cli`（Ubuntu+Windows）、`e2e`（Ubuntu+Windows）、`contract`、`ui`、`runtime`（单容器/MLflow 认证/容器恢复）全部通过；本地无 Docker 命令仅做 `bash -n`；G 现场数据不可得，列为待验证

### 13 · HTTP 契约与性能复测（12-25）

- `contract_map.py` 复跑：67 操作 / 837 请求 = kept 57 + retired-approved 10 + 计划外 0 + added 0；OpenAPI `--check` 通过，`npm run sdk:check` 通过（重新生成只改 CRLF，无内容差异）
- 新增 `recheck_concurrency.py`：200 档固定夹具，预热后 3 轮 × 100 次，1/8/32 并发；04 与当前用同一脚本在同一机器先后交错重跑，`recheck-13-summary.json` 记录两次原始样本
- 第二轮对比（当前 vs 04）：全部 15 个 P95 变化 ≤ +4.0%（最差 tasks@1c +4.0%），吞吐最差 -1.4%（tasks@1c）；groups/entries 在 8/32 并发 P95 降 33–48%、吞吐升 52–84%
- 初测出现未改动路径（tasks/overview）2 倍级波动，判定机器噪声，已保留初测并扩样复测；波动超限的指标只认第二轮 3×100 数据
- 原始历史基线另核：待审 P95 相对原始 351.98ms 降约 92% 通过；题目列表相对原始 80.78ms 为约 35ms（约 -57%，未达 ≥60%，不标通过）；榜单分组/明细在当前机器的 505–214ms 高于原始 280–284ms，跨环境不可比，不标通过；体验场主 JS（Playground 分片）gzip 5,705B 对 P0 前 37,243B 降 84.7%，达到 ≥25%
- 1000 档任务 09 优化后的 1 轮×20 快速样本（仅趋势，不作 3×100 门槛）：groups P95 2730.8→214.6ms、alloc 6632→992KB；entries 623.8→505.1ms、alloc 7562→4738KB；SQL 仍 1/2/2/3/3 ≤3
- 未完整复核：并发脚本只量 P95 与吞吐，分配峰值仅 1000 档串行 1 轮×20 快速样本对 04 基线（未增），未做 3×100 并发分配峰值对比；RFC 的规模行数报告本轮未重算（首版不设行数门槛，沿用上一轮 12,566 行基线）

### 14 · 真实网关/容器恢复演练（本地项完成，真实环境阻塞）

- `bash -n docker/start.sh tests/test_docker_runtime.sh` 通过；本地 `docker --version` 不存在（无 Docker 引擎）；GitHub Actions `runtime` job（`tests/test_docker_runtime.sh`：单容器、MLflow 认证与容器恢复）已在 PR #13 通过
- 本地副本演练 `restore_drill_local.py`：对开发库用 SQLite 在线备份到临时目录，`PRAGMA integrity_check=ok`，逐表 count 与内容摘要和源库一致，副本启动 FastAPI 后 `/healthz`、`/api/v1/leaderboard`、`/api/auth/session` 均 200；该开发库评测表为空，不能替代带历史答卷/评分/追踪的生产一致性副本
- 未验证：真实 Verify LM 网关公开问答与覆盖率、MLflow 真服务联动、生产一致性副本上的账号/令牌/旧题包/授权 Trace 完整访问、生产进程异常退出与回滚；CI runtime 的容器检查不能替代真实网关与生产快照演练
- 未验证（任务 12/G）：生产旧执行/认证队列排空证据、v1 待审为 0、仓外脚本清单、旧镜像与数据库/证据/MLflow 同一时间点快照；本环境无生产访问权限

## 07–14 明细（按依赖顺序）

| # | 任务 | 前置 | 说明 |
|---|------|------|------|
| 07 | 统一答卷与产物证据校验 | 01 ✅ | evaluation_service 复用解包结果，跨上传/封存/重评边界重新验证 |
| 08 | 自动导出与手动补同步共用持久队列 | 03 ✅ | mlflow_score_runs + 提交追踪统一去重 |
| 09 | 简化后台审核和榜单页面 | 04 ✅ 05 ✅ | Admin/Leaderboard 收敛；含 1000 档 entries P95 热点优化 |
| 10 | 修复体验场打开/停止回退 | 04 ✅ 05 ✅ | 以 soak 回放数据对照原始基线 |
| 11 | 评分提交原子性与重评一致性 | 06、07 | _commit_score 失败路径补测试 |
| 12 | 移除正式执行器 | 02✅ 08 11 G | Worker 只留 score/export；执行器引用检查后删除 |
| 13 | HTTP 契约与性能复测 | 09 10 12 | 对照 04 基线（3 轮×100×1/8/32 并发） |
| 14 | 真实网关/容器恢复演练 | 09 10 12 | 无 Docker/真实网关项按 RFC 标记待验证 |

## 恢复指引

环境进程创建恢复后，按此顺序执行：

1. `cd website/backend; $env:PYTHONPATH="..\.."; uv run --no-sync python -m pytest tests/test_evidence_backfill.py -q`（任务 06 验证，迭代修复后提交）
2. 任务 07–11 逐项开发+测试+提交
3. 任务 12：引用检查后移除执行器（G 现场检查的本地部分）
4. 任务 13：`tests/perf/read_paths_bench.py` 复测对照 04 基线
5. 任务 14：本地可做项 + 待验证标记
6. 更新 docs/refactor-log.md 与 Issue #12 → 推分支 → 开 PR

## 遗留事项

- `.tmp-dist/` 未跟踪构建目录已清理
- 任务 04/05 两个提交的 SHA 已补记
- 前端 esbuild 的 npm install-scripts 未批准（构建实际成功，CI 无影响）
- 分支已推送 `refactor/astra-simplify` 并创建 PR #13；Issue #12 已更新勾选 01–11，并附 2026-12-25 进展评论（含未验证/阻塞项）
- 任务 14 真实网关/生产副本与 G 现场检查：无环境，按 RFC 标记阻塞/待验证；Docker/容器恢复由 GitHub Actions runtime job 覆盖（pass）
- 任务 13 原始历史 P95 门槛中，题目列表 -57% 未达 ≥60%，榜单分组/明细跨环境不可比：不标通过；并发分配峰值对比与规模行数报告未重算
- PR #13 的 GitHub Actions 全部通过（cli、e2e、contract、ui、runtime，push 与 pull_request 两套 run）
