# KB-Bench 重构日志

2026-12-28 更新 · `master` · [RFC 0002](rfc/0002-astra-simplify.md) · [第三阶段实测](#phase3-results) · [第三阶段计划](#phase3) · [第三阶段 #15](https://github.com/yangjingo/kb-bench/issues/15) · [第二阶段复核](#acceptance-20261227) · [第二阶段逐项记录](#第二阶段验收-2026-12-25) · [第二阶段 #12](https://github.com/yangjingo/kb-bench/issues/12)

<a name="phase3"></a>

## 第三阶段 · Backend 与 Frontend 简化计划（2026-12-27）

**12 个 PR，分 5 轮推进。** 保留单容器、External Only、两类外部提交、历史授权读取、真实 Harness 体验场与 MLflow 手动比较。减少重复校验、无效查询和前端重复状态。代码基线为 [7329bd9](https://github.com/yangjingo/kb-bench/commit/7329bd9b54f38ea21d052da05847eedea79eff81)，生产有效行 12,323（后端 5,551、前端 4,387）。以下为计划与验收标准，勾选进度以 [第三阶段 #15](https://github.com/yangjingo/kb-bench/issues/15) 为准。

建议从最新 `master` 为每项开短分支（如 `refactor/phase3-b1`），前置合入后同步并复测，逐个 PR 合回 `master`。`refactor/astra-simplify` 已通过 [PR #13](https://github.com/yangjingo/kb-bench/pull/13) 合入 `master`，远端分支已删除。第二阶段代码快照见 [7490100](https://github.com/yangjingo/kb-bench/tree/7490100261c81a0d3badc31765c67d097d64d239)。

### 并行顺序与合入依赖

轮次用于排期，按每项前置决定合入时机，无关任务无需互等。00 为独立 PR。优先启动 00、B1、F1，先用 Playwright 核实 F1、F2 的风险。

| 轮次 | 后端 | 前端 | 契约与集成 |
|---|---|---|---|
| 1 | [B1 历史反馈写锁](#phase3-b1) | [F1 审核冲突](#phase3-f1) | [00 基线](#phase3-00) |
| 2 | [B2 独立轮询](#phase3-b2)、[B4 榜单分组](#phase3-b4)、[B5 题目分页](#phase3-b5) | [F2 报告授权](#phase3-f2) | 复用 00 的夹具 |
| 3 | [B3 发布与租约](#phase3-b3) | 准备权限和空值样例 | [X1 服务端列表契约](#phase3-x1) |
| 4 | [B6 计划与封存证据](#phase3-b6) | [X2 使用生成类型](#phase3-x2) | 复测 03、08 和 SDK |
| 5 | 复测五条读路径 | [F3 题集编辑](#phase3-f3) | [同一 SHA 集成验收](#phase3-done) |

涉及同一文件时，按以下顺序合入以减少冲突。

- `submissions_api.py` 按 B4 → X1 → B6，`submission_tracing.py` 按 B3 → B6。
- `mlflow_score_runs.py` 按 B2 → B3，`Admin.tsx` 按 F1 → X2。
- B4 与 B5 分别扩展已有榜单和分页用例。F1 与 F2 可并行开发，若共改请求逻辑则先合 F1。

[第二阶段 #12](https://github.com/yangjingo/kb-bench/issues/12) 的任务 12/G 与首轮并行，单独修正只读清单，覆盖仅余取消中作业时阻断、local 与 managed 分类、已上传未提交单列和旧镜像预检。B3 对 12/G 的依赖仅限队列代码，无需等现场排空。现场排空、真实网关与 Harness、非空副本、MLflow 追补和回滚继续记录在 [#14](https://github.com/yangjingo/kb-bench/issues/14)。任务 13、14 按同一发布候选 SHA 取证，不计入第三阶段 12 项。

<a name="phase3-results"></a>

### 第三阶段实现与集成复核

**12 项已合入，第三阶段自动化集成验收通过。** 从 [6568480](https://github.com/yangjingo/kb-bench/commit/65684800f123b32c58cafb7c623b315199da45be) 开始，以短分支逐项合入至 [4a46898](https://github.com/yangjingo/kb-bench/commit/4a468982432511eae584ad693feacef74e21a175)。另有第二阶段只读预检 #19、F2 复审修正 #26 和 X1 性能修正 #30、#31。16 个 PR 的最终提交均通过 7 项 GitHub Actions 检查。合入后 [UI](https://github.com/yangjingo/kb-bench/actions/runs/52139266437) 和 [后端、契约、CLI 及端到端检查](https://github.com/yangjingo/kb-bench/actions/runs/52139266451) 再次通过。[PR #31 的检查记录](https://github.com/yangjingo/kb-bench/pull/31/checks)与 71 项本地接口测试使用相同文件树。

#### 各项改动与证据

行数按[规模脚本](../tests/perf/source_size.py)计算。每格为有效行 / 物理行的净变化。X1 另有 OpenAPI JSON +387 物理行，单列到生成文件说明，不计入脚本统计。所有 PR 的依赖声明和锁文件均未变化。

| 任务 | PR · 合入提交 | 生产 | 测试 | 生成代码 | 实测与回归 |
|---|---|---:|---:|---:|---|
| 00 | [#18](https://github.com/yangjingo/kb-bench/pull/18) · [b84506b](https://github.com/yangjingo/kb-bench/commit/b84506b0fedf19139a96082795c7ce95715ffc7d) | 0 / 0 | +253 / +304 | 0 / 0 | 复算 12,566 → 12,323 行，3 项脚本测试和双树 14 份响应摘要通过。耗时和分配分开采样。 |
| B1 | [#16](https://github.com/yangjingo/kb-bench/pull/16) · [2a08cc9](https://github.com/yangjingo/kb-bench/commit/2a08cc904464cc3e36303f1f440d885dcb7ab24f) | +33 / +43 | +146 / +174 | 0 / 0 | WAL 双连接及历史反馈 13 项。阻塞 MLflow 时另一连接能提交。失租、撤销、丢响应、迟到写入均有回归。异步补偿依赖队列继续消费。 |
| F1 | [#17](https://github.com/yangjingo/kb-bench/pull/17) · [3f93fa2](https://github.com/yangjingo/kb-bench/commit/3f93fa2002fe7e7f820104fce4520b598766498d) | +6 / +8 | +56 / +91 | 0 / 0 | 复现 409 后刷新 503 仍可提交。修复后鼠标、键盘都被拦截，刷新成功再确认。两轮定向测试 8/8、3/3。 |
| B2 | [#22](https://github.com/yangjingo/kb-bench/pull/22) · [afd0518](https://github.com/yangjingo/kb-bench/commit/afd0518ae169bda91dc04126000edc6ec8f202bd) | +5 / +5 | +41 / +50 | 0 / 0 | 已完成作业 2,000 条，启动补齐后每轮 INSERT 尝试 2,000 → 0，SELECT 1 次。定向测试 2 项。 |
| B4 | [#21](https://github.com/yangjingo/kb-bench/pull/21) · [05d19fc](https://github.com/yangjingo/kb-bench/commit/05d19fc9254883eca8e2bf2829203f9b0e3fa0ba) | -20 / -20 | +47 / +54 | 0 / 0 | 公开同组 1,000 条，候选行 1,000 → 1。分组、明细各 2 条 SQL，摘要不变。定向回归 4 项。 |
| B5 | [#23](https://github.com/yangjingo/kb-bench/pull/23) · [4643aec](https://github.com/yangjingo/kb-bench/commit/4643aeca0d3ed00f1a5fde894909da50d13fbb7b) | +13 / +22 | +32 / +38 | 0 / 0 | 万题每页 20 条，服务层 3 → 2 条查询，P95 51.63 → 3.54 ms。迁移、旧 ID、分页 3 项通过。HTTP 结果单列。 |
| F2 | [#20](https://github.com/yangjingo/kb-bench/pull/20) · [83d2eea](https://github.com/yangjingo/kb-bench/commit/83d2eea6082cd69578183802c41657abdfe3d454) | +5 / +11 | +65 / +100 | 0 / 0 | 修复换租户残留报告和 Bearer 携带 Cookie。3 项定向回归通过，后续切页发现见 #26。 |
| F2a | [#26](https://github.com/yangjingo/kb-bench/pull/26) · [06ae881](https://github.com/yangjingo/kb-bench/commit/06ae881e275a9c717156a533a3cf00ad544e2e17) | 0 / +1 | +8 / +10 | 0 / 0 | 挂起懒加载分片时，旧版第 6 次轮询稳定复现。隐藏时同步清理后只发 5 次。体验场回放等待末片渲染再测滚动。 |
| B3 | [#25](https://github.com/yangjingo/kb-bench/pull/25) · [3a0e0a7](https://github.com/yangjingo/kb-bench/commit/3a0e0a7995b1a787d11e8690561be38cba75d226) | -26 / -23 | +38 / +43 | 0 / 0 | 共用发布资格，查重后复验租约。03、08、审核反馈与评分事务等联合回归 46 项通过。 |
| X1 | [#24](https://github.com/yangjingo/kb-bench/pull/24) · [548ee8f](https://github.com/yangjingo/kb-bench/commit/548ee8f5f3f0890cf321508ddd0e2af762c4363f) | +55 / +70 | +98 / +112 | +68 / +138 | 两处列表移除 `unknown`，补齐受控执行 409/410 并保留 202。5 项契约用例及 2 项退役与操作 ID 回归通过。待审初测 P95 77.44 → 57.72 ms，峰值 457,387 → 457,348 B。 |
| B6 | [#28](https://github.com/yangjingo/kb-bench/pull/28) · [fbb2b51](https://github.com/yangjingo/kb-bench/commit/fbb2b511cd27faf522169dc4473e18dd40b1c39b) | -3 / 0 | +132 / +157 | 0 / 0 | 新会话读取未受理上传 3 → 2 次 SELECT，单次验证只解包一次。含 2/32 MiB 边界、跨租户及兼容回退的 18 项测试通过。 |
| X2 | [#27](https://github.com/yangjingo/kb-bench/pull/27) · [2267008](https://github.com/yangjingo/kb-bench/commit/2267008079ae05c3fc5da8450606d789e2cee9d3) | -34 / -35 | +62 / +64 | 0 / 0 | 移除 3 份手写类型，只有明确授权时显示下载。SDK、构建以及 API、UI、SSE、列表用例 55/55 通过。 |
| F3 | [#29](https://github.com/yangjingo/kb-bench/pull/29) · [bbcf8b8](https://github.com/yangjingo/kb-bench/commit/bbcf8b8d7a62461cb61ea578feec1449029a2ce6) | +11 / +15 | +101 / +105 | 0 / 0 | 复现旧账号迟到 401 使新账号退出。改为单一编辑状态，手机、键盘、重试、切换草稿与账号等 8 项通过。 |
| X1a | [#30](https://github.com/yangjingo/kb-bench/pull/30) · [b1f3076](https://github.com/yangjingo/kb-bench/commit/b1f3076742f12b674ba253397d9b3d9ebe0c902b) | +1 / +1 | 0 / 0 | 0 / 0 | 待审列表直接编码 JSON。5 × 150 次对照，单并发 P95 34.74 → 31.56 ms，吞吐 +8.0%，分配峰值 +3.2%。14 份响应与 SQL 探测不变。 |
| X1b | [#31](https://github.com/yangjingo/kb-bench/pull/31) · [4a46898](https://github.com/yangjingo/kb-bench/commit/4a468982432511eae584ad693feacef74e21a175) | +7 / +7 | +15 / +17 | 0 / 0 | 列表和详情共用字段投影，避免加载两个完整 ORM 实体。8 并发待审 5 × 150 次，P95 −14.2%，吞吐 +11.7%，分配峰值 −4.5%。 |
| 12/G | [#19](https://github.com/yangjingo/kb-bench/pull/19) · [54dcfdd](https://github.com/yangjingo/kb-bench/commit/54dcfdd3313070b77c5e9a0e882c3f6ebb696e8f) | +19 / +23 | +43 / +52 | 0 / 0 | 第二阶段预检，14 项测试通过。只剩取消中作业时阻断，分列 local、managed 和已上传未提交数量。无现场操作。 |

**生产有效行 12,323 → 12,395（+72）。** 后端 5,551 → 5,635，前端 4,387 → 4,375。B3、B4、B6、X2 共减 83 行。X1 的类型声明和状态码说明增加 55 行，B1、F1、F2、F3 的并发与授权保护合计增加 55 行，B2、B5 和旧数据预检合计增加 37 行。待审序列化和字段投影增加 8 行。生产物理行 14,444 → 14,572。测试有效行 6,799 → 7,936，生成代码有效行 2,505 → 2,573。8,000 行仍为长期目标。

#### 契约、CLI 与权限

在最终代码树执行 71 项隔离测试，记录 766 次可映射的响应。[脱敏记录](../tests/perf/results/phase3-acceptance.json)按操作列出状态、检查类型和 SQL 取回行数。历史的 837 次请求仅有状态计数，无法逐条核对原始响应体。

- 57/57 个保留操作验证了成功内容或空响应，含 15 个 OpenAPI Schema 校验。49 个验证了业务错误，其余 8 个单独核对错误方法 405 和 Allow。对这 8 个 GET 注入数据库不可用，6 个依赖数据库的接口返回 500，状态、内容类型和响应体摘要与基线一致，均未回显模拟异常中的标记。两个存活检查不依赖数据库，仍返回 200，不代表数据库可用。
- 10/10 个退役操作都拒绝访问且返回 detail。无前端构建时均为 404。挂载前端后，由于 SPA 兜底 GET 路由，9 个写操作返回 405，原 GET 返回 404。历史保留操作的状态组合复现 137/138。唯一差异为受控执行新建，队列已满时仍按 External Only 返回 410，已受理重放返回 202，幂等键冲突返回 409。X1 已修正旧的 429 声明。
- Ubuntu、Windows 均通过 CLI 和独立 wheel 端到端用例，覆盖普通答卷及 Terminal-v2 的幂等受理、评分、审核、上榜与重评。旧审核版本保持固定。浏览器检查覆盖 8 个页面。真实 Judge 网关依旧单独验收。

#### 读路径与性能

同机以 1,000 个待审、1,000 个已审核、10,000 道题取样，另测双租户混合夹具。与第三阶段起点相比，固定和混合共 14 个响应摘要全部相同。待审、分组、明细、题目、概览分别为 **1 / 2 / 2 / 2 / 3 条 SQL**。分组查询的候选由 1,000 行降到 1 行，明细仍读取 1,000 行后按配置选优。大题集取 20 条时读取 21 行判断有无下一页。

**历史 HTTP 对照。** 使用同一台共享 Linux 主机，逐一核对 [历史提交](https://github.com/yangjingo/kb-bench/commit/a9f1d6ee7f9b68d7291fbeb984e5d03fab7769b6) 下的 80 份 Python 源文件。以相同夹具和 TestClient 对照历史版本与最终代码。每条路径固定一个 CPU，交替运行两个版本，各 3 轮，每轮预热 5 次，单独探测 SQL，再计时 100 次。取各轮 P95 中位数。五条路径的响应摘要一致。设有降幅目标的 4 条路径全部达标。[逐轮数据](../tests/perf/results/phase3-history-release.json)保留原始样本。题集概览只检查 SQL 上限和响应一致性。

| 路径 | 历史 P95（ms） | 最终 P95（ms） | 降幅 | 目标 | SQL 次数 |
|---|---:|---:|---:|---:|---:|
| 待审列表 | 2092.99 | 69.14 | 96.7% | 60% | 1001 → 1 |
| 榜单分组 | 2223.98 | 64.85 | 97.1% | 40% | 1002 → 2 |
| 榜单明细 | 1156.24 | 192.71 | 83.3% | 40% | 1002 → 2 |
| 公开题目 | 852.91 | 37.85 | 95.6% | 60% | 2 → 2 |
| 题集概览 | 505.14 | 120.95 | 76.1% | — | 2 → 3 |

[早期对照](../tests/perf/results/phase3-read-pairs.json)保留开发期间的样本。早期机器负载变化明显，验收只采用上表的成对测量。

**分页索引的代价。** `ix_dataset_tasks_public_cursor` 命中范围扫描，无临时排序。服务函数 5 个游标交错测量，P95 51.63 → 3.54 ms。已有库增加约 368 KiB，新库约 400 KiB。9 轮 SQLite 直接写入万行含提交、不含解析，中位数 182 → 374 ms。迁移升级、降级中位数 114、29 ms。

**并发防回退。** 沿用 [04](../tests/perf/results/recheck-concurrency-04.json) 和 [13](../tests/perf/results/recheck-13-summary.json) 的并发规模。第 00 项的 PR #18 文案曾列过 `--scale 1000` 命令。本次 1,000 档用于上表的历史 HTTP 对照，并发矩阵使用脚本默认的 200 档。以 200 条待审、200 条已审核、2,000 道题为固定夹具，同一脚本在两版代码间交错启动新进程。计时和 Python 进程分配峰值分开重放。分配峰值包含客户端和线程池，不能解读为单请求内存或 RSS。

1. [首次完整对照](../tests/perf/results/phase3-concurrency.json)使用开发树 `1ad577f` 和 `6568480`，并发 1、8、32 各 3 轮 × 100 次，12/15 组在 5% 内。1 并发待审、1 并发分页、8 并发待审超限。首轮与其他测试共享 CPU，保留全部结果。
2. [单独扩样](../tests/perf/results/phase3-retest.json)以 `bbcf8b8` 对照相同起点，三组各 5 轮 × 150 次。分页和 8 并发待审达到要求。1 并发待审 P95 +10.7%，吞吐 −6.5%，未通过。
3. [#30 专项复测](../tests/perf/results/phase3-review.json)改为直接编码已构造的 JSON 分页结果。相对 `6568480`，5 轮 × 150 次的单并发待审 P95 34.74 → 31.56 ms，吞吐 38.37 → 41.45 次/秒，分配峰值 1,841,728 → 1,900,597 B。14 份探测结果与修正前一致。
4. [`b1f3076` 全量复测](../tests/perf/results/phase3-final.json)的 15 组延迟、吞吐均达标。8 并发待审和分页、32 并发概览的分配峰值超限。[五轮各 150 次扩样](../tests/perf/results/phase3-allocation.json)后，分页和概览达标，待审仍为 +5.195%。
5. #31 改为共用字段投影，避免每行构造 Submission 和 AssessmentSet 两个 ORM 实体。8 并发待审的[五轮复测](../tests/perf/results/phase3-projection.json) P95 369.50 → 316.96 ms，吞吐 33.95 → 37.93 次/秒，分配峰值 4,127,445 → 3,942,406 B。[1、32 并发的专项结果](../tests/perf/results/phase3-review-rest.json)也达到要求。

**候选 `4a46898` 的完整对照。** 两个干净代码树分别对应 `6568480` 和 `4a46898`，各 3 轮 × 100 次。各轮预热 5 次，计时与分配峰值独立采样。下表按各轮中位数计算相对基线的变化。P95、分配峰值上升或吞吐下降超过 5% 即超限。[完整数据](../tests/perf/results/phase3-release.json)中共有 14/15 组达标，五条路径 SQL 均不超过 3 条，固定和混合响应摘要未变。

| 并发 | 路径 | P95 | 吞吐 | 分配峰值 | 判定 |
|---:|---|---:|---:|---:|---|
| 1 | 待审 | -19.60% | +18.83% | +2.62% | 通过 |
| 1 | 榜单分组 | -47.33% | +84.54% | -14.93% | 通过 |
| 1 | 榜单明细 | +41.26% | +1.11% | -14.81% | 超限 |
| 1 | 题目 | -34.19% | +47.19% | -5.38% | 通过 |
| 1 | 概览 | -16.93% | +10.07% | -2.36% | 通过 |
| 8 | 待审 | -14.81% | +12.94% | -3.53% | 通过 |
| 8 | 榜单分组 | -63.94% | +124.49% | -46.96% | 通过 |
| 8 | 榜单明细 | -9.84% | +1.21% | -15.53% | 通过 |
| 8 | 题目 | -11.93% | +15.28% | -11.44% | 通过 |
| 8 | 概览 | -6.97% | +3.59% | +3.17% | 通过 |
| 32 | 待审 | -14.89% | +16.92% | +2.86% | 通过 |
| 32 | 榜单分组 | -59.25% | +134.96% | -43.98% | 通过 |
| 32 | 榜单明细 | -1.80% | -1.24% | -12.17% | 通过 |
| 32 | 题目 | -15.86% | +16.33% | -7.78% | 通过 |
| 32 | 概览 | -13.58% | +11.24% | -6.71% | 通过 |

**超限组扩样。** 对相同提交和夹具再跑 [5 轮 × 150 次](../tests/perf/results/phase3-followup.json)，覆盖原表全部超限组合。1/1 组达标。按原阈值独立判定，保留上表初测值。

| 并发 | 路径 | P95 | 吞吐 | 分配峰值 | 判定 |
|---:|---|---:|---:|---:|---|
| 1 | 榜单明细 | -31.84% | +30.03% | -11.91% | 通过 |

**按原规则扩样后，15 组均达标。** 单并发榜单明细初测 P95 为 52.00 → 73.46 ms，扩样后为 65.75 → 44.81 ms，吞吐 21.55 → 28.02 次/秒。初测与扩样方向反转，无法据此宣称明细稳定加速。测量反映同机合成负载，线上延迟需另看实际流量。

#### 体验场回放

同一台 Linux 主机使用同一 Chromium 脚本和模拟流，先后对 `6568480` 和 `bbcf8b8` 各回放 72 个会话 × 240 个片段。在 GitHub 核对过 `bbcf8b8` 和 `4a46898` 的 `website/frontend` 子树，均为 `9ab41c3`，包含相同的测试和页面代码。两版首屏都发出 8 次请求，12 次停止均拦截迟到片段。体验场分片 gzip 从 RFC 原始 37,243 B 降至 5,703 B（−84.7%），最大 index 包 60,880 → 60,883 B。下表为这次回放的 P95，单位 ms。两轮后台负载不同，观测值不能单独证明代码提速。

| 版本 | 输入 | 发送 | 打开 | 流式 | 工具 | 回到底部 | 停止响应 |
|---|---:|---:|---:|---:|---:|---:|---:|
| 6568480 | 651 | 957 | 1,008 | 647 | 521 | 1,512 | 956 |
| bbcf8b8 | 413 | 781 | 818 | 359 | 290 | 1,047 | 588 |

[回放记录](../tests/perf/results/phase3-acceptance.json)中的 `playground` 为集成初测，`playground_comparison` 为两版约束相同的重跑。

#### 回滚与现场验收

按依赖逆序回退。F3 → X2 → X1，B6 先于 B3、B4 和 X1。如需回退 X1，先撤回 #31 和 #30。回退发布逻辑前核对在途请求、队列和 MLflow 远端结果，B1 清理作业需消费者继续处理。B5 可先退应用，再按需把 Alembic 降到 `20261214_07` 移除索引。未对现场库执行迁移或回退。

[#15](https://github.com/yangjingo/kb-bench/issues/15) 记录第三阶段的实现与集成结果。旧环境排空、非空副本、真实网关和 Harness、MLflow 追补与回滚继续由 [#12](https://github.com/yangjingo/kb-bench/issues/12) 和 [#14](https://github.com/yangjingo/kb-bench/issues/14) 跟踪。

### 逐项验收标准

<a name="phase3-00"></a>

#### 00 · 固定性能、契约与规模基线

第 1 轮 · 无前置依赖 · [recheck_concurrency.py](../tests/perf/recheck_concurrency.py)

**验收**　同一计数脚本在 `56926f8` 与 `7329bd9` 分别复算出 12,566 与 12,323 个生产有效行。保留五条读路径逐轮原始数据，耗时与分配峰值分开测。固定 SHA、机器、依赖和夹具。记录 SQL 次数、返回行数、响应摘要及进程分配峰值。补混合状态、多租户、隐藏题、未绑定旧评分、未审核重评、拒绝与空结果。RFC 历史目标和第三阶段防回退基线分别出表。

<a name="phase3-b1"></a>

#### B1 · 历史审核反馈调用 MLflow 前释放写锁

第 1 轮 · 无前置依赖 · [evaluation_tracing.py](../website/backend/app/evaluation_tracing.py)

**验收**　SQLite 开启 WAL，在模拟导出阻塞时，另一连接仍能写入并提交。撤销、接管、迟到或丢响应时，旧消费者不得覆盖新状态。`export_feedback` 在远程调用前提交短事务。成功和失败回写均核对作业、fence、租约、审核修订与评分版本。对结果不明的远端反馈按版本对账。保留历史读取和重放。

<a name="phase3-f1"></a>

#### F1 · 审核冲突后禁止提交旧版本

第 1 轮 · 无前置依赖 · [Admin.tsx](../website/frontend/src/pages/Admin.tsx)

**验收**　Playwright 覆盖 409 → 刷新失败 → 手动刷新 → 再确认。失败期间鼠标与键盘都不能再次发出审核或重评请求。刷新成功后仅允许用户确认新的 `review_revision` 和 `assessment_set_id`，禁止自动重发。切换账号、搜索、翻页、清空、乱序响应均不串数据，回归关联分页和 401。

<a name="phase3-b2"></a>

#### B2 · 独立 `--watch` 只在启动时补齐历史作业

第 2 轮 · 依赖 00 · [mlflow_score_runs.py](../website/backend/app/mlflow_score_runs.py)

**验收**　2,000 个已完成作业、无积压，首次补齐成功后每轮 0 次 INSERT、1 次 SELECT。补齐失败可重试，新评分与获准 Trace 下一轮可消费。统计 SQL 尝试次数，原来的冲突忽略不等于新增记录。覆盖各写入方的事务入队、失败退避、重启恢复和手动补同步，不自动重放已完成事件。默认容器 Worker 已在启动时补齐。

<a name="phase3-b4"></a>

#### B4 · 精简榜单分组查询并统一分组规则

第 2 轮 · 依赖 00 · [submissions_api.py](../website/backend/app/submissions_api.py)

**验收**　匿名查询同组的 1,000 个公开已审核提交，数据库只向 Python 返回 1 行分组候选。`board_id`、排名、并列、币种与游标不变。使用 `scale=1000, tenants=1, mixed=False`。保留审核固定版本、未绑定旧记录回退、隐藏题租户权限、种子和预算规则。先选有效成绩，再排名，最后筛选。分组与明细的 HTTP P95 分别核验。

<a name="phase3-b5"></a>

#### B5 · 按公开 ID 分页读取题目

第 2 轮 · 依赖 00 · [dataset_service.py](../website/backend/app/dataset_service.py)

**验收**　万题取 20 条，`dataset_tasks` 最多 2 次 SELECT。按公开 ID 跨页无重漏，只返回公开且 `ACCEPTED` 的题目。最大档 HTTP P95 较历史基线下降至少 60%。覆盖首尾、空页、旧导入 ID 不同、内置 Demo 和小题集。概览示例仍按冻结顺序。若新增索引，提交查询计划、体积、导入耗时和迁移回退证据。

<a name="phase3-f2"></a>

#### F2 · 按当前授权管理报告、轮询和 Trace

第 2 轮 · 可独立开发，共改请求逻辑时在 F1 后合入 · [EvaluationReport.tsx](../website/frontend/src/components/EvaluationReport.tsx)

**验收**　登出、换租户或同 ID 换令牌后清除旧结果，忽略迟到 Trace。同身份聚焦不重置，每份报告至多一条轮询链，终态及卸载后停止轮询。分别测会话、Bearer、401、深链、焦点和重试。隐藏题无失败详情。令牌不进入 URL、组件键、缓存键、持久存储或日志。

<a name="phase3-b3"></a>

#### B3 · 统一发布资格与租约校验

第 3 轮 · 依赖 B1、B2、12/G 的队列清单修正 · [evaluation_queue.py](../website/backend/app/evaluation_queue.py)

**验收**　手动入队和发送前使用同一规则，两次均校验。批量唤醒不重放完成事件。03、08 回归通过，查重后至 `start_trace` 前再验租约，失租者不能发送或写终态。校验审核版本、公开性、租户、评分归属和原件。手动拒绝要报错，排队后撤销则跳过。保留指定任务重放，区分 Run 的 owner 与 pending 对账、作业租约和评分事务。

<a name="phase3-x1"></a>

#### X1 · 为题集和审核列表声明响应契约

第 3 轮 · 依赖 00、B4 · [export_openapi.py](../website/backend/app/export_openapi.py)

**验收**　`list_datasets` 和 `list_submissions` 的 200 JSON 响应消除 `unknown`。服务端、OpenAPI、生成 SDK 同一 PR 提交，兼容旧前端。按样例比对字段缺失与 `null`、嵌套摘要、下载权限、错误、游标、路径和操作 ID。覆盖匿名、管理、内置、隐藏、未评分和失败状态。通过契约与 SDK 检查，复测待审 P95 和分配峰值。

<a name="phase3-b6"></a>

#### B6 · 复用已鉴权计划和封存证据读取逻辑

第 4 轮 · 依赖 B3、B4、X1 · [evaluation_api.py](../website/backend/app/evaluation_api.py)

**验收**　全新会话正常读取未受理上传，`_load_bundle` 最多 2 次 SELECT。同一验证内只解包一次。404/409 优先级、已受理过期重试、旧上传槽与 Trial 回退保持一致。跨租户、不同 actor、篡改、缺失、摘要错配和超限均按原规则处理。外部评分与 Trace 保留 2 MiB，历史托管原件评分及错题回看保留 32 MiB。上传、封存、重评、导出各自校验，不跨请求缓存答案。

<a name="phase3-x2"></a>

#### X2 · 前端直接使用生成的列表类型

第 4 轮 · 依赖 X1、F1 · [auth.ts](../website/frontend/src/api/auth.ts)

**验收**　删除三份重复手写结构。只有 `artifact_available === true` 才显示下载入口，下载接口独立鉴权。SDK、构建、API 和 UI 测试通过。替换 `ReviewSubmission`、`ManagedDataset`、`DatasetVersionSummary` 的重复声明。覆盖公开且已有评分但缺下载字段的旧服务、无权限、无原件、隐藏题与授权下载。分别验证匿名无凭据、后台会话禁缓存、私有 Bearer 与 SSE。

<a name="phase3-f3"></a>

#### F3 · 合并题集编辑状态

第 5 轮 · 依赖 X2 · [AdminDatasets.tsx](../website/frontend/src/components/AdminDatasets.tsx)

**验收**　关闭、新建、编辑互斥。草稿或账号切换后迟到结果不能覆盖当前编辑。手机和键盘可完成导入、失败重试、发布及新建版本。验证焦点、取消、文件框重置、目录同步失败清单、上传与发布失败重试、退役确认。新版本继承 track 和可见性，旧版本可查。

<a name="phase3-done"></a>

### 第三阶段关闭条件

B5、B6、F2、F3 及全部前置合入后，在同一候选 SHA 完成集成复测。12 项均有合入与验收证据，且下列结果已回填日志后，方可关闭第三阶段跟踪。第二阶段现场项独立判定。

| 检查 | 通过条件 |
|---|---|
| 兼容性 | 比对 57 个保留操作的正常与失败响应，逐项验证 10 个批准退役操作。覆盖 8 个页面、稳定与兼容 CLI、03/08 全量回归。在 Ubuntu、Windows 安装 wheel，普通答卷和 Terminal-v2 均完成计划、上传、评分、审核、上榜、重评。重复提交只受理一次，重评不改变已审核版本。 |
| 历史目标 | 按 RFC 原始口径，最大档待审、题目列表 P95 各下降至少 60%，榜单分组、明细各下降至少 40%。[固定夹具](../tests/perf/read_paths_bench.py) 五条路径含概览，每条最多 3 条 SQL。另测混合状态和多租户。函数查询次数单独记录，HTTP 未同机对照则标未验证。 |
| 防回退 | 对 00 固定的第三阶段基线与候选做[同机交错复测](../tests/perf/recheck_concurrency.py)。预热后按 1、8、32 并发各至少 3 轮，每轮 100 次，取各轮中位数。各路径 P95 和分配峰值增幅、吞吐降幅均 ≤ 5%。超限保留原始结果并扩样。 |
| 前端 | 通过 SDK 一致性、类型构建、API 和 UI 测试。[体验场回放](../website/frontend/tests/playground-soak.spec.ts) 72 次会话 × 240 片段，覆盖输入、发送、流式更新、回到底部、停止与重试。主 JS gzip 较 RFC 原始基线至少减少 25%，首屏请求数和交互延迟不增加。 |
| 规模与回滚 | 逐 PR 记录生产有效行、物理行、测试、生成物、依赖变化和删除的重复逻辑。保护性增量单列，8,000 行仍为长期目标。B5 若加索引须可逆。X1 先于 X2 部署，回滚顺序相反。回退前核对新增写入与远端发布结果。 |

**回填格式**　任务编号 · PR 链接 · 合入 SHA · 测试及脱敏证据 · 改动前后指标 · 规模变化 · 遗留与回滚方式。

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

12-16 的 28 项候选取舍清单、五种组合测算、第一阶段六批计划与 01–14 的详细验收清单保存在提交 `9d6eea2` 的 `docs/refactor-log.md`；第二阶段验收标准以 [RFC 0002](rfc/0002-astra-simplify.md) 与 [Issue #12](https://github.com/yangjingo/kb-bench/issues/12) 为准。审计清单可用 `git ls-tree -r --name-only 9d6eea2 -- docs/audits/2026-12-16` 查看。
