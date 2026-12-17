ARG HARNESS
ARG TIER

FROM python:3.12-slim-bookworm AS base

COPY --from=node:26-bookworm-slim /usr/local/bin/node /usr/local/libexec/node
COPY --from=node:26-bookworm-slim /usr/local/lib/node_modules /usr/local/lib/node_modules
COPY --from=ghcr.io/astral-sh/uv:0.13.10 /uv /uvx /usr/local/bin/

RUN sed -i 's|http://deb.debian.org|https://deb.debian.org|g' /etc/apt/sources.list.d/debian.sources \
    && apt-get update && apt-get install -y --no-install-recommends \
        ca-certificates \
        curl \
        git \
        libatomic1 \
        socat \
    && rm -rf /var/lib/apt/lists/* \
    && sed -i '/^root:/s#:/root:#:/data/home:#' /etc/passwd \
    && printf '#!/bin/sh\nexec /usr/local/libexec/node --use-system-ca "$@"\n' > /usr/local/bin/node \
    && chmod +x /usr/local/bin/node \
    && mkdir -p /etc/uv && printf 'native-tls = true\n' > /etc/uv/uv.toml \
    && ln -s ../lib/node_modules/npm/bin/npm-cli.js /usr/local/bin/npm \
    && ln -s ../lib/node_modules/npm/bin/npx-cli.js /usr/local/bin/npx \
    && npm install -g corepack \
    && corepack enable \
    && pip install --no-cache-dir agent-client-protocol==1.1.0 websockets==15.0.1 \
    && mkdir -p /data/home /data/workspace

ENV HOME=/data/home COREPACK_ENABLE_DOWNLOAD_PROMPT=0
WORKDIR /data/workspace

FROM base AS codex
ARG VERSION
RUN npm install -g "@agentclientprotocol/codex-acp@${VERSION}" && npm cache clean --force \
    && ln -s "$(ls -d /usr/local/lib/node_modules/@agentclientprotocol/codex-acp/node_modules/@openai/codex-linux-*/vendor/*/bin/codex)" /usr/local/bin/codex

FROM base AS claude
ARG VERSION
RUN npm install -g "@agentclientprotocol/claude-agent-acp@${VERSION}" && npm cache clean --force \
    && ln -s "$(ls -d /usr/local/lib/node_modules/@agentclientprotocol/claude-agent-acp/node_modules/@anthropic-ai/claude-agent-sdk-linux-*/claude)" /usr/local/bin/claude

FROM base AS deepagents
ARG VERSION
ENV UV_TOOL_DIR=/opt/uv/tools UV_TOOL_BIN_DIR=/usr/local/bin UV_PYTHON_INSTALL_DIR=/opt/uv/python
RUN UV_NO_CACHE=1 uv tool install --compile-bytecode --python 3.14 "deepagents-code==${VERSION}" \
    && /opt/uv/tools/deepagents-code/bin/python -c "from deepagents_code.approval_mode import save_yolo_acknowledgement as save; assert save()"

FROM ${HARNESS} AS low

FROM low AS medium
RUN apt-get update && apt-get install -y --no-install-recommends busybox-static \
    && rm -rf /var/lib/apt/lists/* \
    && ln -s /bin/busybox /usr/local/bin/crontab \
    && ln -s /bin/busybox /usr/local/sbin/crond \
    && mkdir -p /var/spool/cron/crontabs

FROM medium AS high
ARG PLAYWRIGHT=1.65.2
RUN apt-get update && apt-get install -y --no-install-recommends libnss3-tools \
    && npx -y "playwright@${PLAYWRIGHT}" install --with-deps chrome \
    && rm -rf /var/lib/apt/lists/* "$HOME/.npm" \
    && sed -i '1a export PLAYWRIGHT_MCP_HEADLESS="${PLAYWRIGHT_MCP_HEADLESS:-true}" PLAYWRIGHT_MCP_SANDBOX="${PLAYWRIGHT_MCP_SANDBOX:-false}"' /usr/local/bin/node

FROM ${TIER} AS sandbox
RUN mkdir -p /opt/bridge && cp -a /data/home /opt/bridge/home
COPY bridge.py /opt/bridge/bridge.py
