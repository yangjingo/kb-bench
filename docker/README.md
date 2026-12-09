# Docker 部署

精简三件套：`Dockerfile`（前端构建 + 后端运行时 + 多 harness CLI，基于 node:25）、`docker-compose.yml`、`deploy.sh`。

## 使用

```bash
bash docker/deploy.sh              # 构建 + 启动 + 健康检查，默认端口 8000
PORT=8080 bash docker/deploy.sh    # 改映射端口
```

首次运行若无 `docker/.env` 会从 `.env.example` 生成模板，需填写凭据后再执行。

## 配置（docker/.env）

- 凭据：模型网关与各 harness Key（VERIFY_LM_* / DEEPSEEK_API_KEY / ANTHROPIC_AUTH_TOKEN 等）。
- 网络预留：`HTTP_PROXY` / `HTTPS_PROXY` / `NO_PROXY`（构建与运行时代理）、`PIP_INDEX_URL`（pip 镜像源）、`NPM_REGISTRY`（npm 镜像源），留空则直连。
- `PORT`：宿主机映射端口（默认 8000）。

## 架构

- 单容器单端口：FastAPI 绑 `0.0.0.0` 托管 API + 前端 dist（SPA 兜底），无 nginx。
- 首次启动自动 seed（仅在 `kb.db` 不存在时，不覆盖运行期数据）。
- 多 harness（PI / OpenCode / DSH / Claude Code）npm CLI 装入镜像；某 CLI 缺失时自动降级 API 直连。
- 持久化卷：`kb-data`（SQLite）、`pi-agent`、`xdg`。
