FROM node:25 AS base
ARG NPM_REGISTRY=https://registry.npmjs.org
ENV NPM_CONFIG_REGISTRY=$NPM_REGISTRY \
    NPM_CONFIG_UPDATE_NOTIFIER=false \
    NPM_CONFIG_STRICT_SSL=false

RUN apt-get update \
    && apt-get install -y --no-install-recommends ca-certificates nginx openssl curl \
    && rm -rf /var/lib/apt/lists/*

FROM base AS build
RUN ARCH=$(uname -m) \
    && curl -fSL -k "https://github.com/astral-sh/uv/releases/download/0.11.2/uv-${ARCH}-unknown-linux-gnu.tar.gz" -o /tmp/uv.tar.gz \
    && tar -xzf /tmp/uv.tar.gz -C /tmp \
    && mv "/tmp/uv-${ARCH}-unknown-linux-gnu/uv" /usr/local/bin/uv \
    && rm -rf /tmp/uv*

ENV UV_DEFAULT_INDEX=https://repo.huaweicloud.com/repository/pypi/simple \
    UV_INSECURE_HOST="github.com release-assets.githubusercontent.com objects.githubusercontent.com repo.huaweicloud.com" \
    UV_PYTHON=3.11 \
    UV_PYTHON_INSTALL_DIR=/opt/python \
    UV_PROJECT_ENVIRONMENT=/opt/venv \
    UV_LINK_MODE=copy

RUN uv python install --no-bin "$UV_PYTHON"

WORKDIR /build/backend
COPY website/backend/pyproject.toml website/backend/uv.lock ./
RUN uv sync --no-dev --group server --default-index "$UV_DEFAULT_INDEX"

WORKDIR /build/frontend
COPY website/frontend/package.json website/frontend/package-lock.json ./
RUN npm ci --replace-registry-host=always --no-audit --no-fund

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
RUN npm install -g --no-audit --no-fund @earendil-works/pi-coding-agent opencode-ai @deepseek-ai/dsh @anthropic-ai/claude-code \
    && rm -rf /root/.npm

ENV PATH=/opt/venv/bin:$PATH PYTHONPATH=/app
COPY --from=build /opt/python /opt/python
COPY --from=build /opt/venv /opt/venv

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
