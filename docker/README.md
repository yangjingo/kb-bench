# KB-Bench 服务部署

[本地预览](../README.md#本地预览) 可直接用 uv 和 Node.js。Compose 部署启动 Web、execute、score、export 四个服务，由 FastAPI 同源托管前端、API 和 wheel。镜像用 `node:25-bookworm-slim` 构建前端，用 Python 3.12 镜像运行后端并携带 Node 和已安装的 Harness。应用镜像标记为 `kb-bench:latest`。

## Compose

在仓库根准备 `docker/.env`。基于 [配置模板](.env.example) 填写数据库、模型网关、代理等所需信息。首次运行缺少文件时，部署脚本生成模板并退出。

```sh
uv build --wheel --out-dir website/frontend/public/downloads
bash docker/deploy.sh
```

部署脚本等待 API 和三个 Worker 健康。宿主端口由 `PORT` 设置，默认 8000，例如 `PORT=8080 bash docker/deploy.sh`。在本机试用可将四个数据库连接变量留空，Web 和 Worker 会共享 `kb-data` 卷内的 SQLite 数据库。

对外部署通过 HTTPS 转发网页、API、健康检查和下载路径，保留外部 Host 与协议。证据槽需要转发 PUT，并允许服务端支持的上传大小。Uvicorn 只应信任直属代理的转发头。需要时把 `KB_ADMIN_ORIGIN` 设置为浏览器使用的完整站点 origin。CLI 用户把对外网址填入 `KB_SITE_API`。

## PostgreSQL 与 Worker 角色

`KB_DATABASE_URL` 指定 Web 的数据库。Compose 分别以 `KB_EXECUTE_DATABASE_URL`、`KB_SCORE_DATABASE_URL`、`KB_EXPORT_DATABASE_URL` 配置三个 Worker，同库使用独立登录。连接串采用 `postgresql+pg8000://USER:PASSWORD@HOST:5432/DB`。

先设置 `PYTHONPATH` 为仓库根目录，用迁移账户执行以下命令，并使用已存在的 PostgreSQL 登录角色名替换参数。在裸机分别为 Worker 注入各自的 `KB_DATABASE_URL` 和 `KB_WORKER_DATABASE_MODE=postgresql`。

```sh
# 在 website/backend，使用迁移账户
uv run --no-sync python -m alembic upgrade head
uv run --no-sync python -m alembic check
uv run --no-sync python -m app.worker_roles execute EXECUTION_ROLE
uv run --no-sync python -m app.worker_roles score SCORING_ROLE
uv run --no-sync python -m app.worker_roles export EXPORT_ROLE
```

Compose 的 Web 启动时也调用 Alembic。因此发布前应使用迁移账户完成升级，确保 Web 连接可访问迁移版本表。角色就绪后，可在对应连接下运行 `python -m app.evaluation_worker execute --check`、`score --check` 或 `export --check`，检查连接和权限。评分角色持有 Golden 与规则读取权限。

在 Web 服务内创建管理员，确保账号写入部署所用的数据库。随后在站点签发评测令牌。

```sh
docker compose --env-file docker/.env -f docker/docker-compose.yml exec web python -m app.auth admin --tenant local
```

[管理员手册](../docs/website.md#签发令牌)

## 证据、MLflow 与恢复

- Web、执行和评分进程共享 `KB_ARTIFACT_ROOT`，Compose 默认使用 `kb-data` 下的 `artifacts`。证据封存后按租户和 SHA-256 寻址。定期执行 `python -m app.evidence_cleanup` 清理过期未提交的槽。
- `KB_EVAL_MLFLOW_TRACKING_URI` 指向评测追踪服务。另部署 MLflow UI 与 [评分同步进程](../docs/website.md#mlflow-评分与追踪)。同步进程要能读取同一评测数据库和证据卷。Web 查找评分 Run 时使用它可访问的跟踪地址，默认由 `KB_EVAL_MLFLOW_UI_URL` 推导，并需具备 MLflow 的读权限。管理员直接访问 MLflow 时由 MLflow 验证身份。
- 迁移既有 SQLite 时，先在空 PostgreSQL 库应用 Alembic，再执行 `python -m app.transfer_sqlite --source kb.db --snapshot /path/to/retained-snapshot.db`。脚本生成一致的 SQLite 快照并核对迁移行数和摘要。
- PostgreSQL 用 `pg_dump -Fc` 备份，连同同一恢复点的制品卷还原到隔离环境。运行 `python -m app.verify_evidence_objects` 核验封存原件。已有结构化记录需要回补证据引用时使用 `app.seal_existing_evidence`。旧作业兼容性维护见 `app.recover_sealed_scores`。

## 托管执行与运行监控

在 `KB_REGISTERED_RUNNERS` 指向的 JSON 中，按 Harness 名配置 `revision`、`environment`、绝对 `argv`、`files` 及其 SHA-256、允许的 `credential_env`。运行器从 stdin 接收任务 JSON 并返回 `output`、可选 `metrics`、`spans` 或 `trace_steps`。详细接入见 [Harness 指南](../docs/harness.md)。

隐藏题的知识快照由 `KB_EVAL_KNOWLEDGE_ROOT` 提供。认证执行需要单独的 Linux 非 root Worker、Bubblewrap 和 `prlimit`。用 `KB_CERTIFIED_RUNNERS` 登记 AgentConfig、模型、隔离环境、根文件系统摘要、入口、租户，再用 `python -m app.evaluation_worker certified` 启动。默认 Compose 不启动认证 Worker。

使用 `KB_EVAL_QUEUE_LIMIT` 和 `KB_EVAL_TENANT_QUEUE_LIMIT` 限制活动作业，`KB_EVAL_RETRY_AFTER_S` 配置退避时间。运维查询 `/api/v2/operations/queue?window_s=3600` 观察租约、终态计数和导出积压，分别需要 `ops:read` 或 `ops:read:all`。

正式发布前在目标环境验证 HTTPS 上传链路、MLflow 直达权限、证据保留与恢复、真实模型快照及正式数据准入。
