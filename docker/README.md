# KB-Bench 部署

部署文件包括 Dockerfile、docker-compose.yml、start.sh 和 mlflow-nginx.conf。mlflow-nginx.conf 配置 MLflow 的认证代理。Dockerfile 构建应用镜像，Compose 使用已构建的镜像启动一个容器，start.sh 在容器内完成数据库初始化、启动服务、退出清理和健康检查。

需要 Docker 和 Docker Compose 2.24+。以下命令在仓库根目录执行。

## 1. 构建镜像

使用 `node:25-bookworm-slim` 构建 `kb-bench:latest` 应用镜像。

```bash
docker build -f docker/Dockerfile -t kb-bench:latest .
```

APT（含安全更新）、pip 和 uv 默认使用清华镜像站。前端和评测工具使用 npmmirror。前端安装时统一替换锁文件中的下载主机，保留版本和完整性校验。需要使用内部 npm 仓库时，可通过 `--build-arg NPM_REGISTRY=...` 指定地址。

运行镜像保留 Python、Node.js、Nginx、OpenSSL 和 curl。uv、python3-venv、前端构建依赖和 npm 下载缓存只用于构建。Pi、OpenCode、DSH 和 Claude Code 一起安装，安装命令失败时构建会停止。容器回归测试在断网环境下逐一检查四个工具能否启动。

## 2. 配置

首次部署直接使用卷内 SQLite。需要修改端口、账户或网关时，在 `docker/.env` 中配置。

```dotenv
KB_IMAGE=kb-bench:latest
PORT=8000
MLFLOW_PORT=8501
KB_ADMIN_USERNAME=admin
KB_ADMIN_PASSWORD=admin123
KB_ADMIN_TENANT=local
KB_MLFLOW_ADMIN_USERNAME=kb-admin
KB_MLFLOW_ADMIN_PASSWORD=kb-admin123

# 需要托管模型或体验场时配置
VERIFY_LM_BASE_URL=
VERIFY_LM_API_KEY=
KB_MODEL_DSV41=
# 公开题集与体验场共用的在线裁判
VERIFY_LM_AUTH_SCHEME=Bearer
VERIFY_LM_MODEL=
SYNTH_LM_BASE_URL=
SYNTH_LM_API_KEY=
# KB_EVAL_MLFLOW_UI_URL=https://mlflow.example.org/#/experiments
```

升级前先备份整个数据卷。旧版通过 PostgreSQL 连接的站点请留在原版本，直到完成独立的数据迁移和验收。本版不自动搬迁外部数据库。检测到旧业务库连接变量时启动会中止，避免误用空库。

KB_IMAGE 必须与已构建或已拉取的应用镜像标签一致。部署服务器可以拉取私有仓库中的应用镜像，然后执行下一步。

## 3. 启动与查看

```bash
docker compose -f docker/docker-compose.yml up -d --wait
docker compose -f docker/docker-compose.yml ps
docker compose -f docker/docker-compose.yml logs --tail=100
```

默认站点为 http://127.0.0.1:8000，管理页面为 /admin。MLflow 操作员入口为 http://127.0.0.1:8501。调整端口和外部访问地址后使用实际部署地址。

首次启动会使用 `KB_ADMIN_USERNAME` 和 `KB_ADMIN_PASSWORD` 创建管理员。已有管理员的密码可在后台修改，也可以用以下命令创建其他管理员。

```bash
docker compose -f docker/docker-compose.yml exec web python -m app.auth admin --tenant local
```

MLflow 使用 `KB_MLFLOW_ADMIN_USERNAME` 指定的独立操作员账号，默认为 kb-admin。密码由 `KB_MLFLOW_ADMIN_PASSWORD` 配置，并保存在数据卷，可以通过有容器管理权限的终端查看。

```bash
docker compose -f docker/docker-compose.yml exec web cat /app/data/.mlflow-admin-password
```

MLflow 的 UI、API 和 artifact 经过认证代理，服务端内部 Tracking 地址为 127.0.0.1:8502。远程部署使用 HTTPS 转发并保留认证。

## 4. 更新与停止

更新源码后重新执行构建命令，再运行启动命令。Compose 本身只引用 KB_IMAGE 指定的应用镜像。

```bash
docker compose -f docker/docker-compose.yml exec web bash /app/start.sh --status
docker compose -f docker/docker-compose.yml exec web bash /app/start.sh --check
docker compose -f docker/docker-compose.yml stop
```

状态和健康检查命令在容器运行时执行。start.sh 在同一容器内维护 API、execute、score、export、MLflow 和认证代理，任一服务退出时关闭所有进程，由 Docker 重启整个容器。容器停止时会终止并回收各进程组。

## 数据保存与迁移

单容器只挂载一个 `kb-data` 卷到 `/app/data`。API 和执行、评分、导出进程共用 `kb.db`，MLflow 独立使用 `mlflow-evaluation.db`。业务证据和 MLflow 制品分别存放在 `artifacts/` 与 `mlflow-artifacts/`。

备份前停止容器，保存完整卷和对应代码版本。恢复时复用该卷，保留操作员凭据、Harness 状态和 SQLite 的 WAL 文件。旧 pi-agent、xdg 卷分别复制到 `pi/`、`xdg/`。

竞技场共用 `VERIFY_LM_BASE_URL` 和 `VERIFY_LM_API_KEY`，各 `KB_MODEL_*` 对应具体模型 ID。`SYNTH_LM_*` 支持独立网关。`VERIFY_LM_MODEL` 指定裁判模型。部署前请完成[公开题集在线判分配置](../docs/website.md#公开题集在线判分)。

默认单容器支持受信知识评测，不提供隐藏集认证和不可信代码隔离。评分和审核是权威记录，MLflow 导出由同一 export Worker 通过持久化队列处理。
