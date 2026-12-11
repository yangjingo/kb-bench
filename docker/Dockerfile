FROM ghcr.io/astral-sh/uv:0.11.2 AS uv

FROM python:3.12-slim-bookworm AS python-build
ARG HTTP_PROXY HTTPS_PROXY NO_PROXY
ENV UV_PROJECT_ENVIRONMENT=/opt/venv UV_PYTHON_DOWNLOADS=never UV_LINK_MODE=copy
COPY --from=uv /uv /usr/local/bin/uv
WORKDIR /build/backend
COPY website/backend/pyproject.toml website/backend/uv.lock ./
RUN uv sync --frozen --no-dev --group server

WORKDIR /build/cli
COPY pyproject.toml ./
COPY src ./src
RUN uv build --wheel --out-dir /wheel

FROM node:24-bookworm-slim AS frontend
ARG HTTP_PROXY HTTPS_PROXY NO_PROXY NPM_REGISTRY
WORKDIR /build
COPY website/frontend/package.json website/frontend/package-lock.json ./
RUN if [ -n "$NPM_REGISTRY" ]; then npm config set registry "$NPM_REGISTRY"; fi \
    && npm ci --no-audit --no-fund
COPY website/frontend/index.html website/frontend/tsconfig.json website/frontend/vite.config.ts ./
COPY website/frontend/src ./src
COPY website/frontend/public ./public
COPY --from=python-build /wheel/ ./public/downloads/
RUN npm run build

FROM python:3.12-slim-bookworm
ARG HTTP_PROXY HTTPS_PROXY NO_PROXY NPM_REGISTRY
ENV PATH=/opt/venv/bin:$PATH PYTHONPATH=/app NPM_CONFIG_UPDATE_NOTIFIER=false
COPY --from=python-build /opt/venv /opt/venv
COPY --from=frontend /usr/local/bin/node /usr/local/bin/node
COPY --from=frontend /usr/local/lib/node_modules/npm /usr/local/lib/node_modules/npm

RUN apt-get update \
    && apt-get install -y --no-install-recommends libatomic1 libstdc++6 nginx-light openssl \
    && rm -rf /var/lib/apt/lists/* \
    && ln -s ../lib/node_modules/npm/bin/npm-cli.js /usr/local/bin/npm
RUN if [ -n "$NPM_REGISTRY" ]; then npm config set registry "$NPM_REGISTRY"; fi; \
    npm i -g --ignore-scripts @earendil-works/pi-coding-agent || true; \
    npm i -g opencode-ai || true; \
    npm i -g @deepseek-ai/dsh || true; \
    npm i -g @anthropic-ai/claude-code || true

WORKDIR /app
COPY --from=frontend /build/dist /app/website/frontend/dist
COPY src /app/src
COPY website/backend/app /app/website/backend/app
COPY website/backend/alembic.ini /app/website/backend/alembic.ini
COPY website/backend/migrations /app/website/backend/migrations
COPY website/backend/seed.py /app/website/backend/seed.py
COPY website/backend/seed_data /app/website/backend/seed_data
COPY docker/start.sh /app/start.sh
COPY docker/supervise.py /app/supervise.py
COPY docker/mlflow-nginx.conf /app/mlflow-nginx.conf

WORKDIR /app/website/backend
EXPOSE 8000 8501
CMD ["bash", "/app/start.sh"]
