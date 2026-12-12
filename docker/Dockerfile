FROM node:25-bookworm-slim AS base
ARG NPM_REGISTRY=https://registry.npmmirror.com
ENV NPM_CONFIG_REGISTRY=$NPM_REGISTRY NPM_CONFIG_UPDATE_NOTIFIER=false

# slim 尚未安装系统 CA，首次访问 HTTPS 镜像使用 Node 自带的根证书。
RUN node -p 'require("node:tls").rootCertificates.join("\n")' > /tmp/ca.crt \
    && sed -i 's|http://deb.debian.org|https://mirrors.tuna.tsinghua.edu.cn|g' /etc/apt/sources.list.d/debian.sources \
    && apt-get -o Acquire::https::CAInfo=/tmp/ca.crt update \
    && apt-get -o Acquire::https::CAInfo=/tmp/ca.crt install -y --no-install-recommends python3 ca-certificates nginx openssl curl \
    && rm -rf /var/lib/apt/lists/* /tmp/ca.crt

FROM base AS build
ENV PIP_INDEX_URL=https://pypi.tuna.tsinghua.edu.cn/simple \
    UV_DEFAULT_INDEX=https://pypi.tuna.tsinghua.edu.cn/simple \
    UV_PROJECT_ENVIRONMENT=/opt/venv UV_PYTHON_DOWNLOADS=never UV_LINK_MODE=copy
RUN apt-get update && apt-get install -y --no-install-recommends python3-venv \
    && python3 -m venv /opt/kb-tools \
    && /opt/kb-tools/bin/pip install --no-cache-dir uv==0.11.2
ENV PATH=/opt/kb-tools/bin:$PATH
WORKDIR /build/backend
COPY website/backend/pyproject.toml website/backend/uv.lock ./
RUN uv sync --frozen --no-dev --group server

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
