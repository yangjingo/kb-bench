# RFC 0002 第二阶段推进进度记录

2026-12-25 · 分支 `refactor/astra-simplify` · 总跟踪 [Issue #12](https://github.com/yangjingo/kb-bench/issues/12)

## 总览：8/14 已提交，6 待开发

| # | 任务 | 状态 | 证据 |
|---|------|------|------|
| 01 | 外部提交 E2E 测试 | ✅ 已提交 `d7dc673` | tests/e2e 2 项通过；CI 独立 e2e job（Ubuntu+Windows） |
| 02 | 升级检查只读清单 | ✅ 已提交 `864f35d` | external_cutover_report 8 类计数；5 项迁移测试；逐表只读指纹；三场景演练 |
| 03 | MLflow 写锁解耦 | ✅ 已提交 `837b065` | mlflow_run_claims 选举；4 项并发测试；后端全量 117 通过 |
| 04 | 性能与 HTTP 基线 | ✅ 已提交 `081f426` | contract-map 67=57+10+0；read-paths 25 项基线 SQL≤3；72×240 回放通过 |
| 05 | Playwright 独立 CI | ✅ 已提交 `ac78bae` | kb-bench-ui.yml；webServer 隔离库 + seed；本地 UI 套件 49/49 |
| 06 | 旧证据补封 | ✅ 已提交（12-25） | 补封逻辑移入 seal_existing_evidence；6 项测试；后端全量 123 passed, 1 skipped |
| 07 | 统一答卷与产物证据校验 | ✅ 已提交（12-25） | 计数定位：上传/封存/首评/重评各只解包 1 次；5 项异常与边界测试 |
| 08 | 自动导出与手动补同步共用持久队列 | ✅ 已提交（12-25） | publish_scores / --watch / --export-traces 都投递并消费持久队列；3 项排队/撤销/隐藏测试 |
| 09–14 | 其余六项 | ⏳ 待开发 | 见下方明细 |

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
- 当前环境无 GitHub 网络与 gh 登录：Issue #12 更新、推送与开 PR 待网络恢复后处理
