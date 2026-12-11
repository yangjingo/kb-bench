# KB-Bench 单容器部署

在仓库根目录执行部署命令。

```sh
bash docker/deploy.sh
```

首次运行会生成 `docker/.env`。镜像构建时生成 CLI wheel 并构建前端。启动脚本在一个容器内运行 FastAPI、执行 Worker、评分 Worker、导出 Worker 和完整 MLflow。FastAPI 同源托管 React 和 wheel。导出进程同步评分 Run、Trace 和审核反馈。

| 入口 | 默认地址 |
|---|---|
| KB-Bench | 宿主端口 `8000`，用 `PORT` 调整 |
| 内置 MLflow | 宿主回环地址 `127.0.0.1:8501`，用 `MLFLOW_PORT` 调整 |

管理员登录后从站点进入 MLflow。需要远程访问时，用受鉴权的 HTTPS 代理对外提供 MLflow 并设置 `KB_EVAL_MLFLOW_UI_URL` 和 `KB_MLFLOW_ALLOWED_HOSTS`。评测站点及证据上传同样通过 HTTPS，代理保留外部 Host 和协议并转发 PUT。

## 存储和管理员

默认 SQLite 适用于受信任的知识评测。命名卷 `kb-data` 保存评测数据库、封存证据、MLflow 数据库及制品。已有 Compose 数据卷随升级复用。

```sh
docker compose --env-file docker/.env -f docker/docker-compose.yml exec web python -m app.auth admin --tenant local
```

在站点管理后台签发令牌。 [管理员手册](../docs/website.md#签发令牌)

## PostgreSQL 与评测隔离

在 `docker/.env` 为 Web、execute、score、export 配置同库的独立登录角色。先用迁移账户运行 `python -m alembic upgrade head`，再分别运行 `python -m app.worker_roles execute EXECUTION_ROLE`、`score SCORING_ROLE` 和 `export EXPORT_ROLE`。新增导出权限随部署重新授权。启动时验证各 Worker 的连接及角色。

隐藏题认证和不可信执行保留独立 Linux Worker、受限账户和原有隔离流程。认证 Worker 以 `python -m app.evaluation_worker certified` 启动。 [Harness 指南](../docs/harness.md#可提交评测)

## 迁移与恢复

- 将既有 SQLite 迁入 PostgreSQL 时，先应用迁移，再用 `python -m app.transfer_sqlite --source kb.db --snapshot /path/to/retained-snapshot.db` 核对迁移行数和摘要。
- PostgreSQL 用 `pg_dump -Fc` 备份，连同同一恢复点的证据目录一起恢复。运行 `python -m app.verify_evidence_objects` 核验原件。
- 证据卷使用 `python -m app.evidence_cleanup` 清理过期暂存槽。旧记录回补使用 `app.seal_existing_evidence`。
- 本地开发可直接运行 [README 中的裸机启动方式](../README.md#本地预览)。
