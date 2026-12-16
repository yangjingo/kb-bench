# 工程精简方案的复测记录

> 本页保留阶段性数据。最新 [8,000 行实施报告](implementation-8k.md)记录当前 **13,727 行**及后端查询复测。[新增下线候选](feature-options.md)尚未实施。

日期为 2026-12-16，源码版本为 `a9f1d6ee7f9b68d7291fbeb984e5d03fab7769b6`。[返回方案](../../rfc/0002-kb-bench-10k.md)

## 结果边界

| 检查 | 结果 | 条件 |
|---|---|---|
| CLI、Harness、Judge 单元测试 | 43 通过 | 当前源码在临时目录构建并安装 wheel。单独解压源码时缺发行包元数据，`version('kb-bench')` 抛错，安装后消失 |
| 后端原版 | 88 通过，1 跳过，6 条警告 | SQLite 和本地测试夹具，跳过 `test_online_demo950_live`。未连接在线模型 |
| API 与前端原版 | 导出契约、SDK 校验、TypeScript 和 Vite 构建通过 | Windows Git 归档一度把 SDK 转为 CRLF，逐行内容相同。用工作区原有 LF 文件复验通过，未重新生成仓库 SDK |
| Playwright 原版 | 40 通过，1 失败 | Windows Chrome 158.0.8127.108，两个并行测试进程，关闭重试。使用独立端口、临时 SQLite 和内置种子。未安装 Playwright 要求的专用 Chromium 版本，改用已安装 Chrome |
| 移动端同步用例复现 | 原用例 3 次均失败，单改模拟匹配后 3 次均通过 | 基线仅匹配无查询串的路径。[实际请求](../../../website/frontend/src/api/auth.ts#L140)带 `?status=pending`，命中未登录的测试后端后 401，引发后台会话失效。[当前同步用例](../../../website/frontend/tests/ui.spec.ts#L739)已匹配带查询参数的路径 |
| 图标实验 | 构建成功，41 项浏览器测试通过 | 只在临时构建时标记图标构造为纯调用，测试副本同时补齐上述模拟。不能将结果记为原版全绿 |
| 查询实验 | Auth 与评测 API 两组 48 通过，1 跳过 | SQL 改动只在独立副本。未将前后端两套试验合并部署 |
| 未覆盖 | Linux 容器恢复、真实模型、远程 WeKnora、生产租户数据、真实容量与跨版本迁移 | 没有对运行中的服务发压测，也没有使用用户令牌、业务库或外部证据 |

## 如何读证据

- [loc.csv](loc.csv) 每个文件列出物理行、空行、仅注释或文档字符串行和有效行。由 Git 跟踪文件逐个读取，Python 用 AST 识别文档字符串并用 tokenize 区分注释，其他语言按 Pygments 2.20.0 词法分类。语言为 Python、TS、TSX、CSS、HTML、Shell 和 Dockerfile。有效行保留单独的括号行。配置数据、锁、文档、SVG、题包、构建结果与依赖目录不计。后续增加语言或模板需核对新增逻辑，不能因扩展名变化漏计。
- `tests` 只含测试目录。生成组固定为 `evaluation.generated.ts`、`chatcn-icons.tsx`、初始 Alembic 迁移 `20261209_01_initialize_benchmark_tables.py`。其他迁移和 `playwright.config.ts` 沿用本次基线计入生产范围。项目内的通用 UI 也继续计入。
- [contracts.json](contracts.json) 中 `routes` 来自应用 Schema 的方法、路径和 operationId，`contract` 是评测 SDK 覆盖的子集，`tables` 反映 ORM 元数据。`cli` 与 `legacy` 从注册器和兼容映射读取。它是清单，不能覆盖响应字段、状态转换及鉴权行为。
- [read-paths.csv](read-paths.csv) 每行是一组场景。SQL 为 SQLAlchemy 执行事件数，时间为毫秒，P50 取中位数，P95 取升序第 59 个值（62 次中的最近秩），百分比按未截断至两位小数的 P50 计算。SHA-256 基于响应 JSON 按字段排序后序列化，保留数组顺序，不含 HTTP 头和原始字节。
- [frontend.csv](frontend.csv) 对照两次 Vite 生产构建的各 JS/CSS 分块。gzip 按 Node zlib 计算，分块哈希随引用变化。浏览器首屏还受共享模块、缓存、网络与渲染影响。

## 读路径实验

环境为 Windows、Python 3.14.3、SQLite 3.50.4、SQLAlchemy 2.1.10、FastAPI 0.166.0。运行使用系统 Python 与当前后端环境的库，在临时目录优先加载本项目的 src。前端用 Node 25.8.1、npm 11.13.0、Vite 5.4.21 和锁文件离线安装依赖。

每档 N 为 20、200、1,000。每个数据库有 N 个模型配置及计划、N 份已审核和 N 份待审核提交，两类都已经评分，各一条评分集。公开数据集有 10N 道合成单选题，所有已审核结果同分且属于同一个 full 榜单，无历史压缩包和托管运行观测。只构造查询所需字段，数据行由 ORM 直接插入，不经过创建计划和 Judge 流程。

| 场景 | 采样请求 | 固定条件 |
|---|---|---|
| review | `GET /api/v2/submissions?status=pending&limit=20` | 测试令牌具有 submission:review，首屏 20 条 |
| groups | `GET /api/v2/leaderboards?dataset=synthetic@one&profile=full` | 匿名，返回一个组 |
| entries | `GET /api/v2/leaderboards/{board_id}/entries?verified_only=true&limit=20` | 匿名，先取分组 ID，再独立测明细 |
| tasks | `GET /api/v2/datasets/synthetic@one/tasks?limit=20` | 匿名，按题号取 20 条 |
| overview | `GET /api/v2/datasets/synthetic@one/overview` | 不改实现，校验分布总题数 |

按 A1、B1、B2、A2 顺序运行独立进程。每个进程每档每条路由先预热 3 次，再串行记录 31 次 TestClient 请求，计时覆盖应用中间件和响应读取，JSON 规范化与断言在计时后。合计 1,860 次有效采样。每组校验请求成功、数量、SQL 次数稳定及响应摘要一致。之后另做 A3 和 B3 两轮验证包复测，新增 930 次采样。各场景响应摘要与 SQL 次数全部一致，原版最大档审核的 P50 升至 630.95 ms，实验版为 9.40 ms，未修改的概览也从 94.52 ms 变为 77.81 ms。绝对耗时有明显波动，故额外复跑单列，避免与预先定义的 A/B/B/A 交错序列混合。

需要另测的边界包括空页、多页、游标恰好落在隐藏数据上、重复配置和并列名次、历史未绑定修订、多个评分集、正在评分与失败状态、管理会话、混合租户与不同组数。真实运行若包含很大的计划快照，解析 JSON 的成本也会变化。

## 验证包

本地配套文件位于 `outputs/kb-bench-audit-a9f1d6e.zip`，属于忽略的审计产物，不随 Git 提交。包中有计数程序、临时库基准、四轮原始样本、实验差异和分块测量。重放实验只在独立源码副本操作，详细说明见包内的 `REPLAY.md`。不需要在线模型、站点令牌或现有数据库。

## 后续前端精简

[前端 P0–P2 回归与构建数据](frontend-p0-p2.md)以移除平台检索后的版本为对照，记录实际代码变更、前端行数、首屏资源、流式回放和测试边界。原始查询实验仍未纳入前端补丁。另见[精简后逐文件统计](loc-after-frontend.csv)和[分块与性能明细](frontend-p0-p2.csv)。
