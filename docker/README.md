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

MLflow 后端仅监听容器内 127.0.0.1:8502，外部端口 8501 经过同容器 Nginx 独立 Basic Auth。默认仅发布到宿主回环。操作员用户名为 `kb-admin`，首次启动生成的密码通过有容器管理权限的终端查看：`docker compose --env-file docker/.env -f docker/docker-compose.yml exec web cat /app/data/.mlflow-admin-password`。密码文件权限为 0600；设置 `KB_MLFLOW_ADMIN_PASSWORD` 并重启可轮换。不要将该密码分发给普通租户管理员；MLflow 是全局操作员界面，不提供租户级隔离。远程访问必须经 HTTPS 转发，保留 Basic Auth，设置 `KB_EVAL_MLFLOW_UI_URL`。站点登录和跳转不替代 MLflow 认证。评测站点及证据上传同样通过 HTTPS，代理保留外部 Host 和协议并转发 PUT。

API、execute、score、export、MLflow 与认证代理由一个轻量进程监督器分别恢复（指数退避、进程组终止）；MLflow 退出不会重启 API。使用 `docker compose --env-file docker/.env -f docker/docker-compose.yml exec web python /app/supervise.py --status` 查看进程状态。健康检查验证六个进程和两个 HTTP 入口；不等同于完整业务就绪测试。

## 存储和管理员

默认 SQLite 适用于受信任的知识评测。命名卷 `kb-data` 保存评测数据库、封存证据、MLflow 数据库及制品。已有 Compose 数据卷随升级复用。

```sh
docker compose --env-file docker/.env -f docker/docker-compose.yml exec web python -m app.auth admin --tenant local
```

在站点管理后台签发令牌。 [管理员手册](../docs/website.md#签发令牌)

## PostgreSQL 与评测隔离

在 `docker/.env` 为 Web、execute、score、export 配置同库的独立登录角色。先用迁移账户运行 `python -m alembic upgrade head`，再分别运行 `python -m app.worker_roles execute EXECUTION_ROLE`、`score SCORING_ROLE` 和 `export EXPORT_ROLE`。新增导出权限随部署重新授权。启动时验证各 Worker 的连接及角色。

默认 Compose 强制单容器受信模式，在计划和运行入口拒绝隐藏集认证，不允许通过登记运行器绕过。隐藏题认证和不可信执行保留独立 Linux Worker、受限账户和原有隔离流程；隔离部署应使用独立启动配置，不使用默认 Compose。认证 Worker 以 `python -m app.evaluation_worker certified` 启动。 [Harness 指南](../docs/harness.md#可提交评测)

## 迁移与恢复

- 将既有 SQLite 迁入 PostgreSQL 时，先应用迁移，再用 `python -m app.transfer_sqlite --source kb.db --snapshot /path/to/retained-snapshot.db` 核对迁移行数和摘要。
- PostgreSQL 用 `pg_dump -Fc` 备份，连同同一恢复点的证据目录一起恢复。运行 `python -m app.verify_evidence_objects` 核验原件。
- 证据卷使用 `python -m app.evidence_cleanup` 清理过期暂存槽。旧记录回补使用 `app.seal_existing_evidence`。
- 本地开发可直接运行 [README 中的裸机启动方式](../README.md#本地预览)。

### MLflow 导出可靠性

评分和已批准的外部 Trace 在业务事务内写入现有 `evaluation_jobs`（`score_export` / `client_trace`）。导出 Worker 启动时补齐历史任务，正常运行时只领取队列任务；失败采用持久化退避，重启后继续，按 Assessment 与审核版本去重。旧的 `mlflow_score_runs` 命令仅用于停掉导出 Worker 后的人工修复，不应与其并行执行。升级 PostgreSQL 部署前需要重授 `score` / `export` 角色的队列写权限。

### 运行时验收

`docker/smoke-runtime.sh` 仅用于无 `docker/.env` 的一次性 CI 工作区：检查 Compose 单服务、MLflow 未认证请求 401、认证健康检查、MLflow 进程独立重启（其余进程 PID 保持不变）及容器重启。真实模型与受控内网代理仍需部署验收。托管 Trace 优先使用实际记录的时间窗；缺少时间戳的步骤仅保留元数据，旧记录明确标记 `export_only`，不会将导出时刻伪装成执行时刻。
