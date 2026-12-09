---
name: kb-bench-cli
description: 用 kb-bench CLI 完成知识评测数据集的交付闭环：查看数据集基本信息与 codehub 下载地址、从 codehub 拉取数据集、把原始题目上传到网站题库、校验并提交评测结果（metrics 格式）到网站榜单。当需要分发/下载/上传评测集、校验或提交评测结果时使用。
---

# kb-bench CLI 数据集交付技能

## 仓库地址（codehub）

```text
ssh://git@kwe-g.codehub.huawei.com:2222/y00842095/kb-bench-kit.git
```

本 SKILL 与评测集随仓库分发：clone 后本文件位于 `docs/skill/kb-bench-cli/SKILL.md`，
评测集位于 `benchmark/<track>/versions/<ver>/evalset.jsonl`（也可用 `kb-bench info` 自动读取 remote）。

## 何时使用本技能

- 想知道评测数据集有什么（版本/题数/统计）以及**从哪里下载**（codehub 地址）；
- 要把原始题目**上传到网站**体验场题库；
- 跑完评测后，要**校验结果文件是否符合 metrics 提交格式**并**提交到网站榜单**。

## 前置条件

- CLI：`uv pip install -e .` 后用 `kb-bench`；内网无 PyPI 时用仓库根启动器 `.\kb-bench.cmd`。
- 上传/提交需要网站在跑（`uvicorn app.main:app`，默认 8000）且持有 `X-Api-Token`（环境
  `KB_API_TOKEN`，默认 `dev-token`）；CLI 参数 `--api/--token` 或环境变量 `KB_SITE_API/KB_API_TOKEN`。
  口令由网站管理员设定与分发：管理员在**启动后端前**把 `KB_API_TOKEN` 设为后端进程环境变量
  （后端不读 .env 文件）；不设置时默认 `dev-token`，仅限本机开发，公网部署务必显式设置。

## 数据集基本信息与下载（info / download）

```bash
kb-bench info                        # 默认 knowledge 线最新冻结版
kb-bench info -d basic@v1.0          # 指定 track@version 或 jsonl 路径
kb-bench info --json                 # 机器可读输出
```

输出包含：版本、题数（ACCEPTED/全部）、难度/策略/题型分布、manifest sha256，以及
**codehub 地址**（自动读 `git remote get-url origin`）和对应下载命令。拿到地址后：

```bash
kb-bench download --repo ssh://git@kwe-g.codehub.huawei.com:2222/<org>/kb-bench-kit.git
kb-bench download --repo <url> --dir <目标目录> --full   # 默认 --depth 1；已存在则 pull
```

数据集在仓库内的位置：`benchmark/<track>/versions/<ver>/evalset.jsonl`（题目-答案-证据 jsonl）。

## 上传原始题目到网站（upload-questions）

```bash
kb-bench upload-questions -d knowledge@v0.1.1 --api http://localhost:8000
kb-bench upload-questions --mode replace ...    # 清空题库后重导（默认 merge=按 id 合并）
kb-bench upload-questions --dry-run ...         # 预览前 2 条，不发送
```

evalset.jsonl → 题库条目（`POST /api/v1/questions/bulk`，字段与网站题库同构：
id/q/ref/level/type/domain/metric/evidence_text/evalset_version；非 ACCEPTED 题目默认过滤）。

## metrics 提交格式（结果文件要求）

网站榜单只认**逐题结果**（服务端重算汇总，不信任客户端合计）。`results.jsonl` 每行至少：

```json
{"id": "c1-l1-001", "pass": true, "retrieval_hit": false, "difficulty": "L1", "question_type": "fact"}
```

| 字段 | 要求 |
|---|---|
| `id` | 必填字符串，**全文件唯一** |
| `pass` | 必填布尔（也接受 `metrics.pass` 嵌套——kb-bench run 原生输出自动展平） |
| `retrieval_hit` | 可选布尔 |
| `difficulty` / `question_type` | 可选字符串（服务端据此重算分维度通过率） |
| 其他字段 | 允许存在，提交时忽略 |

指标口径：`overall` = pass 题数 / 总题数；`retrieval_hit` 同理；`by_difficulty` / `by_type`
由服务端按逐题结果聚合。

## 校验与提交（validate / submit，含管理员核实流）

```bash
# 校验（id 唯一性、pass 类型、可选对照评测集 id 集合）
kb-bench validate outputs/<job>/results.jsonl -d knowledge@v0.1.1

# 提交榜单（model × harness 唯一定位一条榜单记录，重复提交覆盖更新）
kb-bench submit outputs/<job>/results.jsonl \
  --model deepseek-v4-pro --harness DSH \
  -d knowledge@v0.1.1 --api http://localhost:8000 \
  --config-desc "top_k=3,max_steps=3" --note "首轮全量"

kb-bench submit ... --dry-run    # 预览 payload（含评测集 sha256 一致性快照）
```

`-d` 缺省时自动读取 results 同目录 `config.json`（kb-bench run 的 job 目录）里的数据集信息；
`sha256` 取评测集文件快照，用于网站端一致性校验。

**核实流程（重要）**：`submit` 默认进入 **pending 待核实**状态。榜单会同时展示 verified 与
pending 条目，但 pending 带 **「⏳ 未核实」** 徽标（分数仅供参考）；rejected 不外显。
管理员核实放行后徽标消失、进入正式榜单：

```bash
# 管理员：查看待核实提交（--status pending|verified|rejected|all）
kb-bench admin list --api http://localhost:8000
kb-bench admin list --status all

# 核实单条：verify=放行（摘除未核实徽标）/ reject=拒绝（从榜单移除，记录保留可追溯）
kb-bench admin review <model__harness> verify --api http://localhost:8000
kb-bench admin review <model__harness> reject --api http://localhost:8000

# 管理员/可信通道直达核实态（跳过 pending；仍需 token）
kb-bench submit ... --verify
```

同组合（model × harness）重复提交会覆盖旧记录，并**重置回 pending**——已核实数据不能借
覆盖绕过审核。

## 评测怎么跑（进阶）

数据集有了之后，产生 results.jsonl 有两条路：

1. **自带评测网格**（参数语义对齐 harbor / evalscope）：
   `kb-bench run -d knowledge@v0.1.1 -a <agent> --kb <kb> -m <model>`，
   agent = agentic-rag / kb-qa（内置）或 claude-code / opencode / pi / dsh（harness CLI）；
   kb = local / weknora / none。产出 job 目录（config.json + results.jsonl + 报告），断点续跑
   用 `--use-cache outputs/<job>`。详见 `kb-bench run --help`。
2. **任意第三方框架**：按上面 metrics 格式产出逐题 jsonl，直接 validate → submit。

## 常见问题

| 现象 | 处理 |
|---|---|
| submit 校验失败「pass 必须是布尔」 | 结果行缺 `pass`（或 `metrics.pass`）；先 `validate` 定位行号 |
| 榜单条目带「⏳ 未核实」徽标 | 正常：pending 待管理员核实（`kb-bench admin list` 查看，`admin review <id> verify` 放行后徽标消失） |
| 401 invalid X-Api-Token | `--token` 或 `KB_API_TOKEN` 与网站环境不一致 |
| 题库重复题 | merge 模式按 id 覆盖，不会重复；id 冲突以最新一次上传为准 |
| 榜单上同组合更新而非新增 | 设计如此：`model × harness` 唯一定位榜单记录，24h 内可覆盖重提 |
