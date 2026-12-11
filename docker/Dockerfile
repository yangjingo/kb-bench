# 使用 Node.js 25 构建 KB-Bench 镜像。
FROM node:25 AS base
ARG HTTP_PROXY HTTPS_PROXY NO_PROXY NPM_REGISTRY
ENV PATH=/opt/kb-tools/bin:$PATH NPM_CONFIG_UPDATE_NOTIFIER=false

RUN apt-get update \
    && apt-get install -y --no-install-recommends python3 python3-venv ca-certificates nginx-light openssl curl libatomic1 libstdc++6 \
    && rm -rf /var/lib/apt/lists/* \
    && python3 -m venv /opt/kb-tools \
    && /opt/kb-tools/bin/pip install --no-cache-dir uv==0.11.2

FROM base AS build
ENV UV_PROJECT_ENVIRONMENT=/opt/venv UV_PYTHON_DOWNLOADS=never UV_LINK_MODE=copy
WORKDIR /build/backend
COPY website/backend/pyproject.toml website/backend/uv.lock ./
RUN uv sync --frozen --no-dev --group server

WORKDIR /build/frontend
COPY website/frontend/package.json website/frontend/package-lock.json ./
RUN if [ -n "$NPM_REGISTRY" ]; then npm config set registry "$NPM_REGISTRY"; fi \
    && npm ci --no-audit --no-fund

WORKDIR /build/cli
COPY pyproject.toml ./
COPY src ./src
RUN uv build --wheel --out-dir /build/frontend/public/downloads

WORKDIR /build/frontend
COPY website/frontend/index.html website/frontend/tsconfig.json website/frontend/vite.config.ts ./
COPY website/frontend/src ./src
COPY website/frontend/public ./public
RUN npm run build

FROM base AS runtime
ENV PATH=/opt/venv/bin:/opt/kb-tools/bin:$PATH PYTHONPATH=/app
COPY --from=build /opt/venv /opt/venv

RUN if [ -n "$NPM_REGISTRY" ]; then npm config set registry "$NPM_REGISTRY"; fi; \
    command -v pi >/dev/null || npm i -g --ignore-scripts @earendil-works/pi-coding-agent || true; \
    command -v opencode >/dev/null || npm i -g opencode-ai || true; \
    command -v dsh >/dev/null || npm i -g @deepseek-ai/dsh || true; \
    command -v claude >/dev/null || npm i -g @anthropic-ai/claude-code || true

WORKDIR /app
RUN mkdir -p /app/data \
    && ln -s /app/data/pi /app/.pi-agent \
    && ln -s /app/data/xdg /app/.xdg \
    && ln -s /app/data/dsh /app/.dsh-home
COPY --from=build /build/frontend/dist /app/website/frontend/dist
COPY src /app/src
COPY website/backend/app /app/website/backend/app
COPY website/backend/migrations /app/website/backend/migrations
COPY website/backend/alembic.ini website/backend/seed.py /app/website/backend/
COPY website/backend/seed_data /app/website/backend/seed_data
COPY docker/start.sh /app/start.sh
COPY docker/mlflow-nginx.conf /app/mlflow-nginx.conf

WORKDIR /app/website/backend
EXPOSE 8000 8501
CMD ["bash", "/app/start.sh"]
