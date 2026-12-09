# KB-Bench · 网页端（master）

> master 分支 = **网页端**：评测 Harness + 在线评测（榜单/体验场/提交）+ 前端站点。
> 托管单一 Demo 数据集 **demo950**（950 基础知识选择题 30 题：单选 22 + 多选 8）。

## 分支拓扑

| 分支 | 职责 | 数据 |
|---|---|---|
| `master`（本分支） | 网页端 | demo950 托管集（`website/backend/seed_data/evalset_demo950.jsonl`） |
| `knowledge_synth_pipe` | knowledge 线：白皮书原子化合成出题 | 850E 评测集 50 题（v0.1 / v0.1.1） |
| `basic_synth_pipe` | basic 线：950 存量题库筛选质检 | 950 评测集 400 题（v1.0）+ 抽取层 |

完整评测集在各数据集分支维护，冻结版本以 `bench/<线名>/vX.Y` tag 发布；
分级体系总纲见 `docs/benchmark.md`。

## 目录结构

```
├── website/
│   ├── frontend/               # React 18 + TS 站点（Vite，Playwright 测试）
│   └── backend/                # FastAPI：榜单 / 评测集 / 体验场 / 提交校验
│       ├── app/                #   API + 服务层（harness_client / llm）
│       ├── seed_data/          #   托管数据：evalset_demo950.jsonl + 站点内容 JSON
│       └── seed.py             #   JSON → SQLite（kb.db，可重复执行）
├── src/
│   ├── harness/                # 评测 Harness（--sut agentic-rag | weknora；metrics/cli/probe）
│   ├── kb/                     # 统一 KB 接入层（BaseKB 协议 + WeKnora/本地索引 + MCP）
│   ├── bench_cli/              # kb-bench CLI（run / validate / submit / admin）
│   └── synth/                  # 公共工具层（textutil / config；出题管线在 knowledge 分支）
├── docs/                       # harness / website / benchmark（分级总纲）/ weknora / module
└── docker/                     # 部署三件套（Dockerfile / compose / deploy）
```

## 本地运行

```powershell
# 后端（先装依赖：uv sync --dev，镜像源 UV_DEFAULT_INDEX=https://pypi.tuna.tsinghua.edu.cn/simple）
cd website/backend
$env:PYTHONPATH = "<仓库根>;<仓库根>\website\backend"
python seed.py                 # 导入 demo950 → kb.db（bank=30）
python -m uvicorn app.main:app --host 127.0.0.1 --port 8000

# 前端（开发模式 5173，代理 /api → 8000）
cd website/frontend
npm install; npm run dev

# 或生产模式：npm run build 后由 uvicorn 单端口托管 dist（访问 http://127.0.0.1:8000）
```

测试：`website/backend` 下 `python -m pytest tests/`（31 项）。
