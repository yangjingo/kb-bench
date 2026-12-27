# KB-Bench 部署与迁移指南

需要 Docker 和 Docker Compose 2.24+。命令默认在 `docker/` 目录执行。若从仓库根目录执行 Compose 命令，加上 `-f docker/docker-compose.yml`。

## 1. 快速启动

本分支使用 `kb-bench:astra-external`，镜像与挂载的 `start.sh` 须来自同一版本。首次构建使用仓库原始脚本，配置密码后请勿将服务器上的脚本打包。

升级前停止旧入口收件，清点未完成上传，在旧版完成或取消执行作业、处理 v1 待审直报，然后停写并按第 5 节备份。新容器启动时复核执行、认证、取消中任务和 v1 待审，发现未结记录即退出。请恢复旧镜像和对应脚本继续处理，勿直接删除数据库记录。v2 待审、评分与导出不阻塞切换。

```bash
docker build -f Dockerfile -t kb-bench:astra-external ..
docker compose up -d --wait
docker compose ps
docker compose exec -T kb-bench bash /app/start.sh --status
docker compose logs -f kb-bench
```

正常进程为 `api`、`score`、`export`、`mlflow` 和 `mlflow_proxy`。镜像内的 Harness CLI 供体验场使用。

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

首次启动会在 `docker/data/` 中初始化 SQLite。初始管理员和 MLflow 操作员在服务器的 `start.sh` 中设置。镜像、宿主机端口及绑定地址默认由 `docker-compose.yml` 定义。

容器环境变量仍可覆盖脚本默认值，`.env` 可省略。含实际密码的脚本仅保留在服务器上。已有管理员的密码在后台修改。

### 配置与验收 Verify Judge

1. 启动服务，用 `local` 租户管理员登录 `/admin`，打开 **Verify LM**。首次升级到含此页面的源码时，按下文重建镜像并重建容器。
2. 填写 OpenAI 兼容网关的基础地址（如 `https://gateway.example.org/v1`）、认证方式（通常填 `Bearer`）和 API Key。点击 **读取模型列表**，容器会直连网关的 `/models` 接口。从列表中选一个裁判模型。已有配置时，打开页面会自动读取列表。
3. 点击 **试跑两份样例**。容器使用选中的模型验证一对一错。试跑不会保存配置或写入评分记录。通过后点击 **保存配置**。

试跑时按钮显示已等待的秒数。浏览器 Console 中可通过 `[Verify LM]` 查看请求耗时和结果；在 `docker/` 执行 `docker compose logs -f kb-bench` 可查看两份样例各自的开始时间、耗时和判定状态。浏览器等待 45 秒后会提示超时。

新请求和新评分任务会读取 SQLite 中保存的配置。以后可重复试跑和保存，无需重启。网关地址不变时，密钥留空会沿用旧值。首次在线保存前，`VERIFY_LM_*` 环境变量仍可供已有部署使用。保存后可从部署脚本或 `.env` 移除旧裁判变量。数据库备份包含密钥，请限制访问。

先处理完队列，再更换裁判模型或网关。旧计划保留原来的裁判绑定。需要端到端验收时，通过 `/submit` 提交公开题集答卷，确认评分结果达到 `scored` 并返回 `assessment_set_id`。 [评分和审核](../docs/cli.md#评分和审核)

| 错误 | 排查 |
| --- | --- |
| `JUDGE_NOT_CONFIGURED` / `invalid_configuration` | 在后台检查网关、模型和密钥是否已保存。 |
| `request_failed` | 检查容器直连网关的 DNS、网络出口、凭据和模型调用权限。 |
| `invalid_response` / `uncertain` | 检查模型能否稳定返回 `correct` 或 `incorrect` 及判定理由。 |
| `binding_mismatch` | 恢复创建旧计划时的模型和网关，或用新配置创建新计划。 |

判分行为、重试和 demo950 全量真实网关测试见 [公开题集在线判分](../docs/website.md#公开题集在线判分)。

## 3. 构建镜像

镜像预装 Pi、OpenCode 和 Claude Code。提供两个构建入口：

- `Dockerfile` / `Dockerfile.base`：从源码全量构建，重新安装 Python 和 npm 依赖，并构建前端与 CLI wheel。
- `Dockerfile.rc1`：增量构建，复用已有运行时镜像（默认 `kb-bench:v0.2.3`）中的 `/opt/venv`、Python 与系统依赖，只替换应用源码、前端静态产物和启动脚本。依赖清单（`pyproject.toml`、`uv.lock`、`package*.json`）发生变化时应改用全量构建。

### 3.1 全量构建

直连构建。

```bash
docker build -f Dockerfile -t kb-bench:astra-external ..
```

Linux 或 WSL 中，若代理监听 Docker 主机的回环地址，使用主机网络。

```bash
PROXY=http://127.0.0.1:7897
docker build --network=host \
  --build-arg HTTP_PROXY="$PROXY" --build-arg HTTPS_PROXY="$PROXY" \
  --build-arg http_proxy="$PROXY" --build-arg https_proxy="$PROXY" \
  -f Dockerfile -t kb-bench:astra-external ..
```

Windows Docker Desktop 使用 `host.docker.internal` 访问宿主机代理。

```powershell
$proxy = "http://host.docker.internal:7897"
docker build `
  --build-arg HTTP_PROXY="$proxy" --build-arg HTTPS_PROXY="$proxy" `
  --build-arg http_proxy="$proxy" --build-arg https_proxy="$proxy" `
  -f Dockerfile -t kb-bench:astra-external ..
```

内部 npm 仓库可通过 `--build-arg NPM_REGISTRY=<仓库地址>` 指定。构建同一标签的新镜像后，执行 `docker compose up -d --force-recreate --wait` 应用更新。镜像标签须与 `docker compose config --images` 的输出一致。

### 3.2 增量构建 rc 镜像

在依赖清单未变、仅应用代码或前端变更时，可基于已有镜像增量构建。先在仓库根目录准备前端产物和 CLI wheel：

```bash
uv build --wheel --out-dir website/frontend/public/downloads
(cd website/frontend && npm ci && npm run build)
```

再在 `docker/` 目录构建。`BASE_IMAGE` 默认为 `kb-bench:v0.2.3`，可用 `--build-arg` 覆盖：

```bash
docker build -f Dockerfile.rc1 -t kb-bench:v0.2.3-rc1 ..
```

`.dockerignore` 已为增量构建重新纳入 `website/frontend/dist/`。构建后用 `KB_IMAGE=<新镜像> docker compose up -d --force-recreate --wait` 应用更新。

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

### 切换前只读清单与迁移演练

在新版本的 `docker/` 目录运行以下命令，目标为**正在运行的旧容器**。将新脚本从标准输入传入，脚本只依赖 Python 标准库和 SQLite JSON 支持，无需把新模块安装到旧镜像。确认 Compose 项目与挂载对应旧环境，数据库默认路径为 `/app/data/kb.db`，自定义路径请显式传入旧容器的 `KB_DB`。

```bash
docker compose exec -T kb-bench python - < ../website/backend/app/cutover.py
```

脚本以只读模式在同一事务中输出脱敏计数。退出码 0 表示下列四项均为零，2 表示切换受阻。其他错误（包括文件、表或字段缺失）表示预检未完成，需核对旧版本与实际数据库路径。停收和排空后再次执行并保存结果，新容器启动会复核同一清单。

- **阻断切换**　执行队列 `execution_queue`、认证队列 `certified_queue`、取消中运行 `cancelling_runs`、v1 待审直报 `v1_pending_reviews`。即使队列已空，也须等旧版处理完取消请求。
- **移交记录**　未过期的 `active_local_plans` 与 `active_managed_plans` 分列。符合条件的 local 计划仍可补交，managed 计划仅供历史查询，不能恢复正式执行。未上传槽 `unfinished_uploads` 和已上传未提交 `uploaded_unsubmitted` 分列，排除已受理记录。v2 待审、评分和导出积压不阻断切换。

**迁移演练**在隔离副本上覆盖三种状态，逐项记录脱敏计数：

1. **有积压**：清单含未结执行作业或 v1 待审 → 新容器启动退出，退出日志含清单；恢复旧镜像继续处理。
2. **已排空**：阻塞计数归零 → 新容器启动通过，v2 与导出积压由新容器继续消化。
3. **恢复旧版**：旧版运行期间新产生的 v1 直报 → 再次切换必须重新被拦截（`test_v1_pending_after_rollback_blocks_recutover` 覆盖）。

**仓外脚本需替换的命令**：`start.sh worker execute` / `worker certified`（角色已删除，仅保留 `score`、`export`）；CLI 的 `eval --execute` 搭配本机运行器的旧用法（改为外部自跑 Agent + `eval --bundle DIR --execute` 提交）；直接调用已退役的 10 个 v1 HTTP 写操作的脚本（改为 v2 提交或仅读接口）。若存在仓外脚本调用其他入口，在演练记录中列为未核实项，逐条核对后再切换。

### 排查 MLflow Trace 读取失败

在浏览器开发者工具的「网络」中重新打开该 Trace，查看失败请求的 URL、状态码和响应。MLflow 的 Trace 内容请求使用 `/ajax-api/3.0/mlflow/get-trace-artifact`，部分页面使用同一路径的 `2.0` 版本。请求应发到浏览器打开的 MLflow 地址（例如 `http://服务器IP:8501`）。

- `401` 时检查 MLflow 操作员认证是否生效。
- `403` 且 Trace 搜索响应提示来源被拒绝时，检查 `MLFLOW_SERVER_CORS_ALLOWED_ORIGINS` 是否与 MLflow 页面地址的协议、主机和端口完全一致。
- `404` 或 `5xx` 时，在同一时间段查看 `docker compose logs --since=10m kb-bench`。如果仅旧 Trace 失败，核对迁移是否带齐 `data/mlflow-evaluation.db`、`data/mlflow-artifacts/`，以及该实验记录的制品地址。

<a id="数据保存与迁移"></a>

## 5. 数据备份与迁移

默认部署把 `docker/data/` 挂载到容器的 `/app/data`。公开题集位于仓库根目录 `datasets/`，以只读方式挂载到容器 `/app/datasets`，迁移时需与 `data/` 一起准备。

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
