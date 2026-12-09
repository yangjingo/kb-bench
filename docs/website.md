---
version: alpha
name: KB-Bench Website
source_design: https://github.com/yangjingo/Synapse/blob/master/DESIGN.md
merged: 本文档由原 website.md（设计规范 + TODO）与 webapp.md（重写方案）合并简化而成
---

# KB-Bench 网站 · 架构 / 设计 / 测试 / 追踪（唯一文档）

> 站点：`website/`（React + TS 前端 · FastAPI + SQLite 后端，单进程部署）。
> 设计语言：**Warm Minimal Research**，基于上游 [Synapse DESIGN.md](https://github.com/yangjingo/Synapse/blob/master/DESIGN.md)。
> 本文档是站点唯一追踪文档；样式实现对应 `website/frontend/src/styles/site.css`。

## 1. 架构与技术栈

```
website/frontend/  Vite + React 18 + TypeScript + React Router（7 TAB 独立路由页）
  src/pages/ ×7   src/components/   src/api/client.ts（typed fetch + ETag/304）
  src/styles/site.css（Warm Minimal 设计令牌）
        │ dev: vite proxy /api → 8000      prod: build 产物由后端托管（SPA 兜底路由）
        ▼
website/backend/  FastAPI + SQLAlchemy 2.0 + SQLite（kb.db，WAL）
  app/api.py       GET×9（与 JSON 契约同构，含 /mlflow/info・/mlflow/runs）+ POST submissions/votes/arena + chat SSE
  app/services/    aggregation（提交重算）· llm（多模型调用 / 流式 / 工具循环 / 判定）· mlflow_service（提交留档）
  seed.py          导入 seed_data/*（demo950 30 题选择题题库 + 榜单 + roster + faq + changelog）
```

| 选型 | 决定 | 理由 |
|---|---|---|
| 后端 / DB | FastAPI + SQLite（SQLAlchemy 抽象） | 与 harness 同语言；零运维；并发提高后再切 PostgreSQL |
| 前端 | Vite + React 18 + TS + React Router；自写 CSS；原生 fetch | 无组件库、无 react-query，依赖最少 |
| 认证 | 静态 Token（`KB_API_TOKEN`，默认 dev-token） | 仅写接口需要 |
| 部署 | 单进程：dist 由 FastAPI 托管 + SPA 兜底路由 | 一条命令一个端口上线 |

## 2. 页面清单（每 TAB 独立路由页，无锚点滚动）

| TAB | 路由 | 内容 |
|---|---|---|
| 首页 | `/` | Hero + 统计卡 → 项目介绍 → 数据构造管线 → 知识域总览 → 三步开始 → 数据同步架构图 |
| 评测集与示例 | `/evalsets` | 知识域表 → 难度×题型 → 子域分布 → 示例题 → Schema |
| 排行榜 | `/leaderboard` | cannbench 式标签筛选按钮组（视图/指标/类型）+ 组合明细/矩阵 + 待评测名单（30s 条件轮询在线刷新） |
| 体验场 | `/playground` | 真实抽样 / 组合对比 / 对话实测（流式）/ 竞技场盲测（详见 §6） |
| 提交评测 | `/submit` | 四步流程 + TODO：SKILL / CLI 一键提交 |
| 常见问题 | `/faq` | 8 条手风琴 |
| 更新日志 | `/changelog` | 时间线 |

## 3. 数据层与 API

**DB 表**：contents（题库/知识域/roster 等结构化内容）· submissions（榜单主表）· faqs · changelog_entries · votes · roster。

**榜单条目两类**：`baseline`（真实入版）/ `real`（API 提交，服务端重算）。**全站零 MOCK 数据**（2026-12-07 起演示条目全量下线）。

| Method | Path | 说明 |
|---|---|---|
| GET | /api/v1/leaderboard · /evalsets · /playground/bank · /playground/votes · /faq · /changelog · /healthz | 读接口（进程内缓存 + ETag/304） |
| POST | /api/v1/playground/sample {n} | 题库真实随机抽 n 题 × 全部启用模型并行作答 + tokens/耗时统计 |
| POST | /api/v1/playground/answer {question_id, model, harness} | 组合作答（真实模型 + Harness 风格预设） |
| POST | /api/v1/playground/chat {question_id, model, harness} | SSE 流式：thinking / tool_calls / tool_result / content / usage / done |
| POST | /api/v1/playground/arena | 竞技场：随机 1 题双真实模型匿名 A/B |
| POST | /api/v1/playground/votes · GET …/votes | 盲测投票与服务端 tally |
| POST/DELETE | /api/v1/submissions[/{id}] | 提交（token 鉴权，服务端重算）/ 管理下架 |

**性能**（实测）：条件轮询平均 **1.17ms / p95 1.39ms（零传输）**；gzip（榜单 5.8KB→1.4KB）；SQLite WAL；/assets immutable 一年强缓存；路由级代码分割；access log 关闭（启动参数 `--no-access-log`）。

## 4. 模型轴与组合口径（benchmark）

| key | 展示名 | 网关 model_id | 说明 |
|---|---|---|---|
| dsv41 | DS41 FLASH | volcengine/deepseek-v4.1-flash | 精确匹配 |
| glm51 | GLM5.3 FLASH | glm-5.3-flash | 网关 GLM Flash 系列在售版 |
| qwen4 | Qwen4 MAX | qwen4-max | 网关 Qwen4 系列在售版 |
| minimax | MiniMax M3.1 Flash | MiniMax-M3.1-Flash | SYNTH_LM 端点 |
| kimi | Kimi K3.1 Pro | moonshot/kimi-k3.1-pro | 补充对比 |
| step / claude | — | — | 网关未上架 / 未配置（禁用态，KB_MODEL_* 可配） |

**Harness 七槽位**：PI（标准问答）· OpenCode（极简）· DSH（推理链）· AICO（表格优先）· AIDO（多跳规划）· AIDA（保守拒答）· **Claude Code**（Agentic 编码工作流）。当前为作答风格预设（模拟），待真实框架接入后替换。组合 = Model × Harness 自由笛卡尔选择。

**Claude 定位修正**：Claude 是 Harness（Claude Code），不是模型。

## 5. 设计规范（Warm Minimal · 8 色令牌）

| 令牌 | 值 | 站点映射 |
|---|---|---|
| canvas | `#EEEDE4` | 页面底色 `--bg` |
| surface | `#F9F8F3` | 卡片/表格底 `--panel` |
| module | `#EDEDE4` | 表头/次要面板 `--panel-2` |
| coordinator | `#E9EBEF` | 筛选器底/分组容器 `--panel-3` |
| primary | `#F9E5D2` | compute 高亮 `--brand-soft`：当前步骤、选中 chip、Hero 强调词底 |
| storage | `#EEEFDF` | 通过/冻结状态底 `--ok-soft` |
| ink | `#30302D` | 正文与**主行动色**（按钮、强调、分数条、时间线圆点） |
| outline | `#99998F` | 边框 `--line`；弱分隔 `--line-soft: #C9C8BC`（派生） |

**功能扩展色**（仅状态语义 pill）：通过 `#5A7248` · 警示 `#8A6A2A` · 失败 `#8F3D2A` · 题型 `#6B5B8A`。**禁用**：阴影、渐变、高光、装饰纹理；无图标；无动效（无平滑滚动/过渡/涟漪）；每个 TAB 独立路由页；Logo = 纯文字衬线「KB·Bench」。

**排版**：站点标题衬线（Georgia/宋体系）；正文与组件名 sans（组件名 600 字重）；数字 tabular-nums；间距按上游刻度（组内 16–22 / 组间 36–52 / 节点内边距 10–16）。

**插图**（arch-sync.svg 等）：节点表+边表驱动；16:9；正交布线、开放式箭头、箭尖贴接收端口；控制线 1.0–1.2px / 主路径 1.5–1.8px / 条件虚线；同类节点同形同色；700px 与 360px 双尺寸验收。

## 6. 体验场（真实模型在线评测）

| 模式 | 内容 |
|---|---|
| 真实抽样（默认） | 题库（demo950 托管集 30 题选择题）真实随机抽 5 → 全部启用模型并行作答 → 完整题面 + PASS/FAIL + tokens + 耗时 |
| 组合对比 | Model × Harness 自由组合 → 选题生成单条回答（含判定与参考答案对照） |
| 对话实测 | SSE 流式 Chatbot：thinking（reasoning 双字段兼容）/ tool_calls / tool_result（服务端执行：search=证据回填、calculator=受限安全计算）/ content，多轮工具循环最多 3 轮 |
| 竞技场盲测 | 随机 1 题双真实模型匿名 A/B → 投票 → 揭晓身份与指标（票数服务端统计） |

判定：确定性代码（数值全覆盖 pass；覆盖率 ≥0.8 记 key_match）。检索模式：证据直供（gold-evidence）。usage：网关 usage 字段，缺失按 ~1.6 字符/token 估算并标「估算」。

## 7. 测试

| 套件 | 命令 | 数量 | 覆盖 |
|---|---|---|---|
| pytest（backend/tests/） | `.venv/Scripts/python -m pytest tests -q` | 32 | 读契约 / 401 鉴权 / 服务端重算 / 覆盖重提 / DELETE / 投票 / judge 单元 / MLflow 提交 run 往返 |

## 7.5 MLflow 提交留档（每次提交 = 一次 run）

- 后端 `app/services/mlflow_service.py`：POST /submissions 成功即起一个 run
  （实验 `kb-bench-web`，跟踪库 sqlite:///<仓库根>/mlflow.db，均可 env 覆盖：
  `MLFLOW_TRACKING_URI` / `MLFLOW_EXPERIMENT_WEB` / `MLFLOW_UI_URL`）。
- run 内容：params（model/harness/evalset_version/config/n_items）· metrics（overall/retrieval_hit/n_pass）
  · artifact `qa_judge.json` —— 逐题 **<Q, ANS(参考)> + 在线裁判判决（judge_pass/metric）**。
- API：`GET /api/v1/mlflow/info`（UI 地址等，导航栏 MLflow 入口）、`GET /api/v1/mlflow/runs?limit=20`（提交页 Runs 表）。
- MLflow UI 本地启动：`mlflow ui --backend-store-uri sqlite:///mlflow.db --port 8500`（完整版 mlflow，非 skinny）。
| Playwright（frontend/tests/） | `npx playwright test` | 24 | 7 路由渲染 + console/pageerror 零错误监控 / 筛选按钮组 / 矩阵 / 题目 Combobox / 真实抽样 / 对话实测流式 / 竞技场投票 / FAQ / TODO 卡 / 架构图 / 导航 |

## 8. 实施记录（精简）

| 日期 | 事项 | 结果 |
|---|---|---|
| 12-04 | 静态站四页面上线（已退役，资产迁移） | ✓ |
| 12-07 | Warm Minimal 设计语言（上游 token 化）+ 全站去图标/去动效 + TAB 独立页面 | ✓ |
| 12-07 | React+TS + FastAPI+SQLite 重写（P1–P4）| ✓ 冒烟通过 |
| 12-07 | 性能优化：进程内缓存 + ETag/304（条件轮询 1.17ms）+ gzip + WAL + immutable + 代码分割 + 关 access log | ✓ |
| 12-07 | 真实模型 5 题评测上榜（DeepSeek v4.1-flash 0.60，确定性判定）| ✓ |
| 12-07 | Playwright 24 用例上线，修复 3 个运行时 Bug（ScrollToTop cleanup 崩溃 / 投票字面量 / Suspense 包 Nav）| ✓ |
| 12-07 | 体验场重构：50 题题库真实抽样 + Model×Harness 组合作答 + 流式 Chatbot 多轮工具循环 + tokens/耗时统计 + 零 MOCK | ✓ |
| 12-07 | 首版提交 `0fd1c41`（51 文件：前端源码/后端源码/种子数据/双测试套件/唯一文档） | ✓ |

**历史 Bug 备查**：① ScrollToTop 简写箭头把 scrollTo 返回值存为 cleanup，新版 Chromium 真值非函数 → 路由切换整树崩溃（用户报错根因）；② 投票字面量大写被后端枚举 422 静默吞掉；③ Nav 被包进 Suspense 导致切换时导航消失。均已修复并有测试覆盖。

## 9. TODO

- [ ] Dockerfile + docker-compose（挂载 kb.db）
- [ ] SKILL / CLI 一键提交：`kb-bench login / submit / status`
- [ ] 提交表单页面（当前 API + 手工递交）
- [ ] 多评测集版本筛选（950 域 v1.0 冻结后）
- [ ] 聚合生成器 + 静态导出双通道（CDN 兜底）
- [ ] 补齐占位链接（开源仓库 / 评测体系设计）——MLflow 入口已上线（导航 + 提交页 Runs 表）
- [ ] 移动端窄屏逐页走查

## 10. 本地运行与维护

```bash
# 后端（托管前端 dist，访问 http://localhost:8000）
cd website/backend
.venv/Scripts/python seed.py
.venv/Scripts/python -m uvicorn app.main:app --port 8000 --no-access-log

# 前端 dev（vite proxy /api → 8000）
cd website/frontend
npm install --registry=https://registry.npmmirror.com
npm run dev          # 测试：npx playwright test / npm run build
```

维护约定：样式/结构改动 → 同步 site.css 与本文 §5；模型/数据契约变更 → 同步 llm.py、types/dto.ts、§3/§4；临时脚本用完即删（命名 `_*tmp*`，勿入库）。
