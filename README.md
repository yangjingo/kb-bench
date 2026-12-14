# KB-Bench

KB-Bench 评测由模型和 Harness 组成的 Agent。冻结计划固定题目、执行条件与评分规则，服务端从提交的证据重算分数。管理员审核后，公开结果才会进入总榜。

仓库内置公开的 `demo950@demo950`，共 30 道选择题。CLI 下载的数据只含作答输入，标准答案由评分服务持有。

## 提交评测

1. 向站点管理员获取服务根网址与令牌，分别设置为 `KB_SITE_API` 和 `KB_API_TOKEN`。
2. 打开站点的 `/submit`，点击「复制给 Agent」并粘贴到 Harness。Agent 确认网址和令牌后会自行下载 [KB-BENCH-SUBMIT.md](website/frontend/public/KB-BENCH-SUBMIT.md) 和 CLI wheel。也可手动下载后执行。
3. Agent 先核对当前会话的 Harness 名称、实际版本、精确模型 ID 和供应商，再用 `list` 查找数据集和 Profile。你确认配置和运行方式后，Agent 才会创建计划。
4. 预览后运行评测或上传外部答卷，使用 `submission_id` 查分和跟踪审核。

将 `WHEEL_URL` 换成实际下载地址或本地 wheel 路径。

```sh
uvx --from "WHEEL_URL" python -m bench_cli.cli doctor
uvx --from "WHEEL_URL" python -m bench_cli.cli list
```

公开数据集可直接列出和下载。创建计划、提交和读取私有评分使用管理员签发的令牌。

## Docker 部署

Compose 默认使用本地的 `kb-bench:v0.2.3` 镜像。站点使用 `8000` 端口，管理员入口为 `/admin`，MLflow 使用 `8501` 端口，数据保存在 `docker/data/`。服务器上的应用配置集中在 `docker/start.sh`，无需创建 `.env`。

| `start.sh` 中的变量 | 配置说明 |
| --- | --- |
| `KB_MLFLOW_PUBLIC_ORIGIN` | 填浏览器访问 MLflow 的协议、主机和端口，例如 `http://192.0.2.10:8501`，将示例 IP 换成服务器 IP。该地址同时用于管理员跳转和 Trace 请求的来源校验。 |
| `KB_ADMIN_USERNAME`、`KB_ADMIN_PASSWORD`、`KB_ADMIN_TENANT` | 首次创建的 KB-Bench 管理员账号、密码和租户。已有管理员的密码在后台修改。 |
| `KB_MLFLOW_ADMIN_USERNAME`、`KB_MLFLOW_ADMIN_PASSWORD` | 登录 MLflow 的独立操作员账号和密码。 |
| `VERIFY_LM_API_KEY` | Verify Judge 的网关密钥。若更换网关或裁判模型，同时调整 `VERIFY_LM_BASE_URL`、`VERIFY_LM_AUTH_SCHEME` 和 `VERIFY_LM_MODEL`。模型调用从容器直连。 |

Compose 会只读挂载 `start.sh`。保存配置后，在仓库根目录运行下面的命令即可应用，无需为配置变更重建镜像。含实际密码或密钥的脚本仅保留在服务器，构建镜像使用仓库中的原始脚本。

```bash
cd docker
docker compose up -d --force-recreate --wait
docker compose exec -T kb-bench bash /app/start.sh --check
```

配置好 Verify Judge 后，执行 `docker compose exec -T kb-bench bash /app/start.sh --check-judge`。出现 `Verify Judge OK` 表示真实网关正确判定了一份正确答案和一份错误答案。此命令需要包含 `app.judge_check` 的镜像。 [镜像构建、裁判验收与数据迁移](docker/README.md)

## 本地预览

准备 uv、Python 3.10+ 和 Node.js 25。先在仓库根构建 wheel，再构建前端。

```sh
uv build --wheel --out-dir website/frontend/public/downloads
cd website/frontend
npm ci
npm run build
```

在另一个终端，从仓库根设置 `PYTHONPATH`。PowerShell 使用 `$env:PYTHONPATH = (Get-Location).Path`，Bash 使用 `export PYTHONPATH="$PWD"`。然后启动 API。默认使用 `website/backend/kb.db`，并托管已构建的前端。

```sh
cd website/backend
uv sync --locked
# 仅首次初始化本地数据时执行 seed.py
uv run --no-sync python seed.py
uv run --no-sync python -m uvicorn app.main:app --host 127.0.0.1 --port 8000
```

打开 [本地站点](http://127.0.0.1:8000/)。开发前端时可在 `website/frontend` 运行 `npm run dev`，Vite 会把 API 请求转发给本地的 8000 端口。审核和签发令牌前先创建管理员。评测评分至少需要独立的评分 Worker。 [启动 Worker 和管理员](docs/website.md#本地进程)

## 文档

| 需要做什么 | 文档 |
|---|---|
| 下载数据、执行、提交、查分或封装外部答卷 | [CLI 使用指南](docs/cli.md) |
| 管理数据集、发放令牌、审核及使用 MLflow | [网站与管理员手册](docs/website.md) |
| 部署 Web 和 Worker、迁移数据库、备份恢复 | [Docker 与服务部署](docker/README.md) |
| 理解冻结数据和评分口径 | [评测数据说明](docs/benchmark.md) |
| 接入或排查 Harness | [Harness 接入指南](docs/harness.md) |
| 核查协议、指标定义和验收范围 | [技术规格](docs/spec.md) |
