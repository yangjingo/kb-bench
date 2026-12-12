# KB-Bench 部署

部署文件包括 Dockerfile、docker-compose.yml、start.sh 和 mlflow-nginx.conf。mlflow-nginx.conf 配置 MLflow 的认证代理。Dockerfile 构建应用镜像，Compose 使用已构建的镜像启动一个容器，start.sh 在容器内完成数据库初始化、启动服务、退出清理和健康检查。

需要 Docker 和 Docker Compose 2.24+。以下命令在仓库根目录执行。

## 1. 构建镜像

使用 Node.js 25 构建 `kb-bench:latest` 应用镜像。

```bash
docker build -f docker/Dockerfile -t kb-bench:latest .
```

镜像构建时安装 Python、uv、Nginx 和 OpenSSL，并按锁文件安装应用依赖。

## 2. 配置

首次部署可以直接启动，默认使用卷内 SQLite。连接已有 PostgreSQL 时，启动前创建 docker/.env，四个连接指向同一个数据库并使用分别配置的角色。

```dotenv
KB_IMAGE=kb-bench:latest
PORT=8000
MLFLOW_PORT=8501
KB_ADMIN_USERNAME=admin
KB_ADMIN_PASSWORD=admin123
KB_ADMIN_TENANT=local
KB_MLFLOW_ADMIN_USERNAME=kb-admin
KB_MLFLOW_ADMIN_PASSWORD=kb-admin123

# PostgreSQL 部署时取消以下四行注释并填写实际连接
# KB_DATABASE_URL=postgresql+pg8000://kb_web:PASSWORD@HOST:5432/kb_bench
# KB_EXECUTE_DATABASE_URL=postgresql+pg8000://kb_execute:PASSWORD@HOST:5432/kb_bench
# KB_SCORE_DATABASE_URL=postgresql+pg8000://kb_score:PASSWORD@HOST:5432/kb_bench
# KB_EXPORT_DATABASE_URL=postgresql+pg8000://kb_export:PASSWORD@HOST:5432/kb_bench

# 需要托管模型或体验场时配置
VERIFY_LM_BASE_URL=
VERIFY_LM_API_KEY=
KB_MODEL_DSV41=
# 公开题集的可选在线裁判
KB_JUDGE_MODE=objective
VERIFY_LM_AUTH_SCHEME=Bearer
VERIFY_LM_MODEL=
SYNTH_LM_BASE_URL=
SYNTH_LM_API_KEY=
# KB_EVAL_MLFLOW_UI_URL=https://mlflow.example.org/#/experiments
```

PostgreSQL 角色配置见 [管理员手册](../docs/website.md)。升级前备份已有数据库和证据，使用迁移账户应用 Alembic 迁移，再通过 app.worker_roles 分别授权 execute、score、export。启动脚本会检查 Worker 的连接和权限。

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

仅使用一个 kb-data 卷，挂载到 /app/data。目录保存封存证据、MLflow 元数据与产物、操作员凭据，以及 pi/、xdg/、dsh/ 下的 Harness 状态。SQLite 模式的业务库也位于该卷，PostgreSQL 模式的业务数据位于配置指定的外部 PostgreSQL。

旧部署的 kb-data 继续复用。旧 pi-agent、xdg 卷的内容分别复制到 kb-data 的 pi/、xdg/ 后再启用新版。迁移时同时保存 PostgreSQL dump、数据卷和对应代码版本，迁移步骤见 [SPEC](../docs/spec.md)。

竞技场共用 `VERIFY_LM_BASE_URL` 和 `VERIFY_LM_API_KEY`，各 `KB_MODEL_*` 对应具体模型 ID。`SYNTH_LM_*` 支持独立网关。`VERIFY_LM_MODEL` 指定裁判模型。启用 `KB_JUDGE_MODE=online` 前请完成[公开题集在线判分配置](../docs/website.md#公开题集在线判分)。

默认单容器支持受信知识评测，隐藏集认证仍使用独立隔离部署。评分和审核是权威记录，MLflow 导出由同一 export Worker 通过持久化队列处理。
