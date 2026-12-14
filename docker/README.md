# KB-Bench 部署与迁移指南

需要 Docker 和 Docker Compose 2.24+。命令默认在 `docker/` 目录执行。若从仓库根目录执行 Compose 命令，加上 `-f docker/docker-compose.yml`。

## 1. 快速启动

本地已有 `kb-bench:v0.2.3` 时可以直接启动。若镜像以 tar 包交付，先用 `docker load -i <镜像文件>` 导入。

```bash
docker compose up -d --wait
docker compose ps
docker compose logs -f kb-bench
```

| 服务 | 默认地址 | 说明 |
| --- | --- | --- |
| Web / 管理后台 | `http://127.0.0.1:8000` | 后台路径为 `/admin`。没有域名时，可从可信网络访问 `http://<服务器IP>:8000/admin`。HTTP 会明文传输凭据和 Cookie。 |
| MLflow UI | `http://127.0.0.1:8501` | 网页和制品下载经过认证代理。容器内部 Tracking 端口为 `8502`。 |

从其他电脑管理服务器时，把 `start.sh` 中 `KB_MLFLOW_PUBLIC_ORIGIN` 的默认值改成浏览器访问 MLflow 的地址。使用服务器 IP 或反向代理时，都填写浏览器地址栏里的协议、主机和端口。

```bash
KB_MLFLOW_PUBLIC_ORIGIN="${KB_MLFLOW_PUBLIC_ORIGIN:-http://192.0.2.10:8501}"
```

同一个地址用于管理员页面跳转和 MLflow Trace 的来源校验。保存后执行 `docker compose up -d --force-recreate --wait`。Compose 以只读方式挂载服务器上的 `start.sh`，脚本修改无需重建镜像。

## 2. 配置

首次启动会在 `docker/data/` 中初始化 SQLite。管理员和 MLflow 操作员账号、模型网关和密钥都可在服务器的 `start.sh` 中设置。默认镜像、宿主机端口及绑定地址由 `docker-compose.yml` 定义，沿用默认值即可。

已有的容器环境变量和 `docker/.env` 仍会覆盖脚本默认值。迁移到脚本配置时，把需要保留的应用配置填入服务器脚本，再将旧 `.env` 改名留作备份。配置了真实密码或 API 密钥的脚本只保留在服务器上，并限制文件读取权限。构建镜像使用仓库中的原始脚本。已有管理员的密码在后台修改。

### 配置与验收 Verify Judge

公开题集的 API 和评分 Worker 由 `start.sh` 统一加载裁判配置。修改脚本顶部的 `VERIFY_LM_BASE_URL`、`VERIFY_LM_AUTH_SCHEME` 和 `VERIFY_LM_MODEL` 可更换默认网关、认证方式和模型。网关地址填写 OpenAI 兼容的 API 基础 URL，例如 `https://gateway.example.org/v1`。确认网关获准处理题干、答卷和参考答案。

使用脚本默认网关和模型时，只需在服务器的 `start.sh` 中把 `VERIFY_LM_API_KEY` 的默认值换成真实密钥。

```bash
export VERIFY_LM_API_KEY="${VERIFY_LM_API_KEY:-你的网关密钥}"
```

`start.sh` 会清除大小写的 `http_proxy`、`https_proxy` 和 `all_proxy`，API、Worker 与裁判探针都从容器直连模型网关。构建镜像时仍可传入代理。

若已有评分任务，先处理完队列再更换裁判模型或网关。验收命令需要包含 `app.judge_check` 的镜像。镜像准备好后，修改网关、模型或密钥只需重新创建容器。

```bash
docker compose up -d --force-recreate --wait
docker compose exec -T kb-bench bash -n /app/start.sh
docker compose exec -T kb-bench bash /app/start.sh --check-judge
```

`bash -n` 检查容器内脚本能否读取和解析。`--check-judge` 启动 Python 模块 `app.judge_check`，复用正式的 Judge 向真实网关发送两份合成答案，校验一对一错，不写入业务评分记录。看到 `Verify Judge OK` 后，通过站点 `/submit` 提交一份公开题集答卷，确认查询结果达到 `status: scored` 并返回 `assessment_set_id`。[评分和审核](../docs/cli.md#评分和审核)

| 错误 | 排查 |
| --- | --- |
| `JUDGE_NOT_CONFIGURED` / `invalid_configuration` | 检查脚本中的网关、模型和密钥，以及已有环境覆盖项。 |
| `request_failed` | 检查容器直连网关的 DNS、网络出口、凭据和模型调用权限。 |
| `invalid_response` / `uncertain` | 检查模型能否稳定返回 `correct` 或 `incorrect` 及判定理由。 |
| `binding_mismatch` | 恢复创建旧计划时的模型和网关，或用新配置创建新计划。 |

判分行为、重试和 demo950 全量真实网关测试见 [公开题集在线判分](../docs/website.md#公开题集在线判分)。

## 3. 从源码构建镜像

镜像预装 Pi、OpenCode 和 Claude Code。

直连构建。

```bash
docker build -f Dockerfile -t kb-bench:v0.2.3 ..
```

Linux 或 WSL 中，若代理监听 Docker 主机的回环地址，使用主机网络。

```bash
PROXY=http://127.0.0.1:7897
docker build --network=host \
  --build-arg HTTP_PROXY="$PROXY" --build-arg HTTPS_PROXY="$PROXY" \
  --build-arg http_proxy="$PROXY" --build-arg https_proxy="$PROXY" \
  -f Dockerfile -t kb-bench:v0.2.3 ..
```

Windows Docker Desktop 使用 `host.docker.internal` 访问宿主机代理。

```powershell
$proxy = "http://host.docker.internal:7897"
docker build `
  --build-arg HTTP_PROXY="$proxy" --build-arg HTTPS_PROXY="$proxy" `
  --build-arg http_proxy="$proxy" --build-arg https_proxy="$proxy" `
  -f Dockerfile -t kb-bench:v0.2.3 ..
```

内部 npm 仓库可通过 `--build-arg NPM_REGISTRY=<仓库地址>` 指定。构建同一标签的新镜像后，执行 `docker compose up -d --force-recreate --wait` 应用更新。镜像标签须与 `docker compose config --images` 的输出一致。

## 4. 常用运维

```bash
# 创建额外管理员
docker compose exec kb-bench python -m app.auth admin --tenant local

# 查看 MLflow 操作员密码
docker compose exec kb-bench cat /app/data/.mlflow-admin-password

# 查看进程状态与健康检查
docker compose exec kb-bench bash /app/start.sh --status
docker compose exec kb-bench bash /app/start.sh --check

# 停止服务
docker compose stop
```

### 排查 MLflow Trace 读取失败

在浏览器开发者工具的「网络」中重新打开该 Trace，查看失败请求的 URL、状态码和响应。MLflow 的 Trace 内容请求使用 `/ajax-api/3.0/mlflow/get-trace-artifact`，部分页面使用同一路径的 `2.0` 版本。请求应发到浏览器打开的 MLflow 地址（例如 `http://服务器IP:8501`）。

- `401` 时检查 MLflow 操作员认证是否生效。
- `403` 且 Trace 搜索响应提示来源被拒绝时，检查 `MLFLOW_SERVER_CORS_ALLOWED_ORIGINS` 是否与 MLflow 页面地址的协议、主机和端口完全一致。
- `404` 或 `5xx` 时，在同一时间段查看 `docker compose logs --since=10m kb-bench`。如果仅旧 Trace 失败，核对迁移是否带齐 `data/mlflow-evaluation.db`、`data/mlflow-artifacts/`，以及该实验记录的制品地址。

<a id="数据保存与迁移"></a>

## 5. 数据备份与迁移

默认部署把 `docker/data/` 挂载到容器的 `/app/data`。

| 路径 | 用途 |
| --- | --- |
| `data/kb.db` | 业务、账号、评测与审核记录 |
| `data/artifacts/` | 评测证据 |
| `data/mlflow-evaluation.db` | MLflow 实验、运行和追踪记录 |
| `data/mlflow-artifacts/` | MLflow 制品 |
| `data/pi/`、`data/xdg/`、`data/dsh/` | Harness 状态与凭据 |

备份包括整个 `data/`、隐藏文件和 SQLite 附属文件（若存在），应限制访问权限。另存部署配置与镜像版本。迁移命令需要 Bash、`sqlite3` 和 `sha256sum`，在源站和目标机各自的 `docker/` 目录用有权读取备份文件的账号执行。

### 5.1 源站停写与备份

先暂停接收提交和新评测，等队列中的任务完成，再停止容器。源站保持停写直到切换完成，避免快照漏掉后续提交。

源站和目标机分别在当前 Bash 会话中定义只读行数统计函数，输出用于比对。

```bash
db_counts() {
  local db=$1 table count
  shift
  for table in "$@"; do
    count=$(sqlite3 -readonly "$db" "SELECT COUNT(*) FROM $table;") || return 1
    printf '%s\t%s\t%s\n' "$db" "$table" "$count"
  done
}

row_counts() {
  db_counts data/kb.db submissions evaluation_submissions submission_artifacts assessment_sets assessments &&
  db_counts data/mlflow-evaluation.db runs trace_info assessments
}
```

在源站执行以下命令。完成后，将输出目录中的归档和校验文件一起传到目标机。

```bash
set -euo pipefail
umask 077
docker compose stop

test -s data/kb.db
test -s data/mlflow-evaluation.db
test "$(sqlite3 -readonly data/kb.db "SELECT COUNT(*) FROM evaluation_jobs WHERE status IN ('queued', 'running');")" = 0

BACKUP=$(mktemp -d "${TMPDIR:-/tmp}/kb-bench-backup.XXXXXXXX")
row_counts > "$BACKUP/rows.tsv"
(cd data && find . -type f -exec sha256sum {} +) > "$BACKUP/files.sha256"
tar -czf "$BACKUP/data.tar.gz" data
(cd "$BACKUP" && sha256sum data.tar.gz > data.tar.gz.sha256)
printf '%s\n' "$BACKUP"
```

### 5.2 目标机独立恢复与校验

在目标机的独立仓库副本中操作，使用空的 `docker/data/`。备好镜像并核对 `start.sh`，保持数据库和制品位于默认挂载路径。验收使用独立 Compose 项目名、容器名和回环端口。验收期间保持生产流量关闭，禁止手动运行 `seed.py` 或执行 `docker compose down -v`。

```bash
set -euo pipefail
umask 077
BACKUP=/绝对路径/已传输的备份目录
STAGE=$(mktemp -d "${TMPDIR:-/tmp}/kb-bench-restore.XXXXXXXX")

(cd "$BACKUP" && sha256sum --quiet -c data.tar.gz.sha256)
tar -xzf "$BACKUP/data.tar.gz" -C "$STAGE"
(cd "$STAGE/data" && sha256sum --quiet -c "$BACKUP/files.sha256")

mkdir -p ./data
test -z "$(ls -A ./data)"
cp -a "$STAGE/data/." ./data/
test -s ./data/kb.db
test -s ./data/mlflow-evaluation.db
(cd ./data && sha256sum --quiet -c "$BACKUP/files.sha256")
row_counts > "$STAGE/restored-rows.tsv"
diff -u "$BACKUP/rows.tsv" "$STAGE/restored-rows.tsv"

PROJECT=kbrestore-$(date +%Y%m%d%H%M%S)
export KB_CONTAINER_NAME="$PROJECT"
export PORT=127.0.0.1:18000 MLFLOW_PORT=18501 MLFLOW_BIND_HOST=127.0.0.1
export KB_EVAL_MLFLOW_UI_URL='http://127.0.0.1:18501/#/experiments'
DC=(docker compose -p "$PROJECT" -f docker-compose.yml)

"${DC[@]}" up -d --wait --wait-timeout 240
"${DC[@]}" ps
"${DC[@]}" exec -T kb-bench bash /app/start.sh --check
```

如果设置了 `KB_ADMIN_ORIGIN`，验收时将它设为 `http://127.0.0.1:18000`，切换前改为正式入口。若发现空库或校验失败，停止恢复流程，检查挂载和备份。

### 5.3 验收

1. 用 `http://127.0.0.1:18000` 确认 `/healthz`、`/api/v1/leaderboard` 和 `/submit` 均返回 `200`。访问 `http://127.0.0.1:18501/health`，未认证时应返回 `401`，使用 MLflow 操作员账号后应返回 `200`。
2. 用 `row_counts` 复核核心表行数。公开榜单按审核状态筛选，单独核对实际展示条数。
3. 登录 `/admin` 抽查榜单、评分和证据下载。在 MLflow 抽查已有 Run 的问题、答复、Trace 和制品下载。验收仅抽查已有记录。
4. 保持生产流量关闭，执行 `"${DC[@]}" restart`，再用 `"${DC[@]}" up -d --wait --wait-timeout 240` 等待健康检查通过，复核数据。

### 5.4 切换与回滚

- **切换**：确认源站仍停写。使用反向代理时，将入口指向目标实例。使用 IP 直连时，在目标机把验收端口改为正式端口，再用同一项目重新创建容器，继续挂载同一份 `data/`。恢复正式的 `KB_ADMIN_ORIGIN` 和 MLflow UI 地址，验证外部访问与登录，再开放目标机收件。保持旧站停止。
- **切换前失败**：停止目标实例。确认目标机没有接收生产写入后，恢复旧站服务。
- **切换后无新写入**：停止目标机收件并切回旧入口，恢复旧服务。
- **切换后已有新写入**：先停目标机收件，再停止目标容器并备份其完整 `data/`。核对新增提交、评分、制品和账号变更，完成补迁与验收后再恢复旧站。

### 从旧版 `kb-data` 命名卷迁移

先停止旧容器，保留容器与命名卷。把旧容器的完整 `/app/data` 复制到空目录，再按源站步骤生成备份与校验文件。以下命令中的容器名按实际部署替换。

```bash
set -euo pipefail
mkdir -p ./data
test -z "$(ls -A ./data)"
docker cp kb-bench-web-1:/app/data/. ./data/
```

使用 PostgreSQL 的旧站点需先完成独立的数据库迁移与验收。

### 固化调试容器的启动配置

需要把 `kb-debug` 提交为支持直接 `docker run` 的镜像时，写入运行环境与启动命令。

```bash
docker commit \
  --change 'ENV PATH=/opt/venv/bin:/usr/local/sbin:/usr/local/bin:/usr/sbin:/usr/bin:/sbin:/bin' \
  --change 'ENV PYTHONPATH=/app' \
  --change 'WORKDIR /app/website/backend' \
  --change 'EXPOSE 8000 8501' \
  --change 'CMD ["bash", "/app/start.sh"]' \
  kb-debug kb-bench:v0.2.3
```
