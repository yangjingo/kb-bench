# 网络配置预留（留空直连；值经 docker/.env → compose build args 注入）
ARG HTTP_PROXY=""
ARG HTTPS_PROXY=""
ARG NO_PROXY="localhost,127.0.0.1"
ARG PIP_INDEX_URL=""
ARG NPM_REGISTRY=""

# ---- Stage 1: 前端构建（vite → dist）----
FROM node:25-bookworm-slim AS frontend
ARG HTTP_PROXY HTTPS_PROXY NO_PROXY NPM_REGISTRY
WORKDIR /build
COPY website/frontend/package.json website/frontend/package-lock.json ./
RUN npm ci --no-audit --no-fund
COPY website/frontend/index.html website/frontend/tsconfig.json website/frontend/vite.config.ts ./
COPY website/frontend/src ./src
COPY website/frontend/public ./public
RUN npm run build

# ---- Stage 2: 运行时（Node 跑 harness CLI + Python 跑 FastAPI）----
FROM node:25-bookworm-slim
ARG HTTP_PROXY HTTPS_PROXY NO_PROXY PIP_INDEX_URL NPM_REGISTRY
ENV PATH=/opt/venv/bin:$PATH \
    NPM_CONFIG_UPDATE_NOTIFIER=false

# Python 运行时 + 后端依赖
RUN set -e; \
    apt-get update; \
    apt-get install -y --no-install-recommends python3 python3-venv; \
    rm -rf /var/lib/apt/lists/*; \
    python3 -m venv /opt/venv; \
    PIP_ARGS=""; [ -z "$PIP_INDEX_URL" ] || PIP_ARGS="--index-url $PIP_INDEX_URL"; \
    /opt/venv/bin/pip install --no-cache-dir $PIP_ARGS \
      "fastapi>=0.110" "uvicorn[standard]>=0.29" "sqlalchemy>=2.0" "pydantic>=2.6"

# 多 harness CLI（任一安装失败不阻断构建；缺失时后端自动降级 API 直连）
RUN set -e; \
    NPM_ARGS=""; [ -z "$NPM_REGISTRY" ] || NPM_ARGS="--registry $NPM_REGISTRY"; \
    npm i -g --ignore-scripts $NPM_ARGS @earendil-works/pi-coding-agent || true; \
    npm i -g $NPM_ARGS opencode-ai || true; \
    npm i -g $NPM_ARGS @deepseek-ai/dsh || true; \
    npm i -g $NPM_ARGS @anthropic-ai/claude-code || true; \
    node "$(npm root -g)/@anthropic-ai/claude-code/install.cjs" || true

WORKDIR /app
COPY --from=frontend /build/dist /app/website/frontend/dist
COPY src /app/src
COPY website/backend/app /app/website/backend/app
COPY website/backend/seed.py /app/website/backend/seed.py
COPY website/backend/seed_data /app/website/backend/seed_data

WORKDIR /app/website/backend
EXPOSE 8000
CMD ["python", "-m", "uvicorn", "app.main:app", "--host", "0.0.0.0", "--port", "8000"]
