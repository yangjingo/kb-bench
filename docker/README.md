# KB-Bench 部署

部署文件包括 Dockerfile、docker-compose.yml、start.sh 和 mlflow-nginx.conf。mlflow-nginx.conf 配置 MLflow 的认证代理。Dockerfile 构建应用镜像，Compose 使用已构建的镜像启动一个容器，start.sh 在容器内完成数据库初始化、启动服务、退出清理和健康检查。

需要 Docker 和 Docker Compose 2.24+。除非另有说明，以下命令均在仓库根目录执行。

## 1. 使用预构建镜像启动

本地已有 `kb-bench:v0.2.3` 时，可以直接启动。若镜像以 tar 文件交付，先用 `docker load -i <镜像文件>` 导入。Compose 直接引用镜像，并显式指定 `PATH`、`PYTHONPATH`、工作目录和启动命令。

```bash
docker compose -f docker/docker-compose.yml up -d --wait
docker compose -f docker/docker-compose.yml ps
docker compose -f docker/docker-compose.yml logs -f kb-bench
```

在 `docker/` 目录内执行时可简写为 `docker compose up -d` 和 `docker compose logs -f kb-bench`。Web 默认地址为 `http://127.0.0.1:8000`，管理页面为 `/admin`。MLflow 操作员入口为 `http://127.0.0.1:8501`。宿主机默认发布 8000 和 8501 端口。

没有域名时，可以从可信网络访问 `http://服务器IP:8000/admin` 登录。HTTP 下管理员凭据和会话 Cookie 会以明文传输。

## 2. 构建镜像

基础镜像使用 `node:25`，APT 使用 Debian 默认源。uv 0.11.2 从 GitHub Releases 下载，再安装 Python 3.11。后端通过华为云 PyPI 索引安装依赖，`uv sync` 会在构建阶段按该索引重新解析原有锁文件。前端和评测工具使用 npm 官方仓库，前端安装时统一替换锁文件中的下载主机，并保留版本和完整性校验。内部 npm 仓库可通过 `--build-arg NPM_REGISTRY=...` 指定。

构建配置适配使用自签证书的代理。uv 下载使用 `curl -k`，uv 为列出的 GitHub 和华为云主机放宽证书校验，npm 通过 `NPM_CONFIG_STRICT_SSL=false` 关闭严格证书校验。请在可信的构建网络使用这些设置。

如果构建容器可以直连依赖仓库，执行以下命令。

```bash
docker build -f docker/Dockerfile -t kb-bench:v0.2.3 .
```

如果需要代理，将下列地址改为构建容器可访问的 HTTP 代理。示例同时传入大小写参数，供 APT、curl、uv 和 npm 使用。

在 Linux 或 WSL 中，如果代理监听在 Docker 主机的回环地址上，使用主机网络。示例端口为 `7897`。

```bash
PROXY=http://127.0.0.1:7897
docker build --network=host \
  --build-arg HTTP_PROXY="$PROXY" --build-arg HTTPS_PROXY="$PROXY" \
  --build-arg http_proxy="$PROXY" --build-arg https_proxy="$PROXY" \
  -f docker/Dockerfile -t kb-bench:v0.2.3 .
```

在 Windows 上使用 Docker Desktop 时，通过 `host.docker.internal` 访问宿主机代理。若在 WSL 内独立运行 Docker，需确认代理在 WSL 内可达，Windows 的 `127.0.0.1` 可能与 WSL 不互通。

```powershell
$proxy = "http://host.docker.internal:7897"
docker build `
  --build-arg HTTP_PROXY="$proxy" --build-arg HTTPS_PROXY="$proxy" `
  --build-arg http_proxy="$proxy" --build-arg https_proxy="$proxy" `
  -f docker/Dockerfile -t kb-bench:v0.2.3 .
```

代理参数只供构建步骤使用，无需写入 `docker/.env`。如果拉取 Node 基础镜像时超时，需在 Docker 引擎或 Docker Desktop 中另行配置代理。

运行镜像保留 Python 解释器、虚拟环境、Node.js、Nginx、OpenSSL 和 curl。uv、前端构建依赖和 npm 下载缓存只用于构建。Pi、OpenCode、DSH 和 Claude Code 一起安装，安装命令失败时构建会停止。容器回归测试在断网环境下逐一检查四个工具能否启动。

### 固化调试容器的启动配置

如果镜像来自调试容器 `kb-debug`，Compose 已提供启动配置。需要让提交后的镜像也能独立通过 `docker run` 启动时，可将这些配置写入镜像。容器内手动执行的 `export` 只影响该进程及其子进程。

```bash
docker commit \
  --change 'ENV PATH=/opt/venv/bin:/usr/local/sbin:/usr/local/bin:/usr/sbin:/usr/bin:/sbin:/bin' \
  --change 'ENV PYTHONPATH=/app' \
  --change 'WORKDIR /app/website/backend' \
  --change 'EXPOSE 8000 8501' \
  --change 'CMD ["bash", "/app/start.sh"]' \
  kb-debug kb-bench:v0.2.3
```

## 3. 配置

首次部署在 `docker/data/` 中初始化 SQLite。需要修改镜像、端口、账户或网关时，在 `docker/.env` 中配置。从仓库根目录执行 Compose 时加上 `--env-file docker/.env`，使镜像和宿主机端口等配置也参与解析。

```dotenv
KB_IMAGE=kb-bench:v0.2.3
PORT=8000
MLFLOW_PORT=8501
# 仅允许从宿主机访问 MLflow 时取消注释
# MLFLOW_BIND_HOST=127.0.0.1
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

`KB_IMAGE` 可指定私有仓库中的应用镜像，须与已构建或已拉取的标签一致。容器运行时如需外网代理，在 Compose 中取消代理配置的注释，并将 `https_proxy` 与 `no_proxy` 设为部署环境所需的值。代理地址须能从容器访问。

对外部署时请在首次启动前设置管理员和 MLflow 操作员密码，并通过 HTTPS 转发 MLflow。管理页面内的 MLflow 链接应使用浏览器可达的 `KB_EVAL_MLFLOW_UI_URL`。

## 4. 运维

首次启动会使用 `KB_ADMIN_USERNAME` 和 `KB_ADMIN_PASSWORD` 创建管理员。已有管理员的密码可在后台修改，也可以用以下命令创建其他管理员。此处命令从 `docker/` 目录执行。

```bash
docker compose exec kb-bench python -m app.auth admin --tenant local
```

MLflow 使用 `KB_MLFLOW_ADMIN_USERNAME` 指定的独立操作员账号，默认为 `kb-admin`。密码由 `KB_MLFLOW_ADMIN_PASSWORD` 配置，并保存在数据目录，可以通过有容器管理权限的终端查看。

```bash
docker compose exec kb-bench cat /app/data/.mlflow-admin-password
```

MLflow 的 UI、API 和 artifact 经过认证代理，服务端内部 Tracking 地址为 `127.0.0.1:8502`。

更新源码后重新构建镜像，再运行启动命令。查看进程状态、检查服务健康和停止容器的命令如下。

```bash
docker compose exec kb-bench bash /app/start.sh --status
docker compose exec kb-bench bash /app/start.sh --check
docker compose stop
```

状态和健康检查命令在容器运行时执行。start.sh 在同一容器内维护 API、execute、score、export、MLflow 和认证代理，任一服务退出时关闭所有进程，由 Docker 重启整个容器。容器停止时会终止并回收各进程组。

## 数据保存与迁移

`docker/data/` 挂载到容器的 `/app/data`。API 和执行、评分、导出进程共用 `kb.db`，MLflow 使用 `mlflow-evaluation.db`。业务证据和 MLflow 制品分别存放在 `artifacts/` 与 `mlflow-artifacts/`。Pi、XDG 和 DSH 的运行状态分别保存在 `pi/`、`xdg/`、`dsh/`。

如果旧版使用 `kb-data` 命名卷，升级前先停止旧容器并备份完整数据卷。保持旧容器可供读取，在新容器首次启动前把旧 `/app/data` 的完整内容复制到空的 `docker/data/`。以下命令在仓库根目录执行，将 `kb-bench-web-1` 替换为旧容器的实际名称。

```bash
mkdir -p docker/data
docker cp kb-bench-web-1:/app/data/. docker/data/
```

日常备份前先停止容器，保存完整数据目录和对应镜像版本。恢复时保留操作员凭据、Harness 状态和 SQLite 的 WAL 文件。更早版本的独立 pi-agent 和 xdg 卷分别复制到 `pi/`、`xdg/`。使用 PostgreSQL 的旧站点应在完成独立数据库迁移和验收后再升级。

竞技场共用 `VERIFY_LM_BASE_URL` 和 `VERIFY_LM_API_KEY`，各 `KB_MODEL_*` 对应具体模型 ID。`SYNTH_LM_*` 支持独立网关。`VERIFY_LM_MODEL` 指定裁判模型。部署前请完成[公开题集在线判分配置](../docs/website.md#公开题集在线判分)。

默认单容器支持受信知识评测，不提供隐藏集认证和不可信代码隔离。评分和审核是权威记录，MLflow 导出由同一 export Worker 通过持久化队列处理。
