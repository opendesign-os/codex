FROM python:3.12-slim-bookworm AS base

COPY --from=node:26-bookworm-slim /usr/local/bin/node /usr/local/bin/
COPY --from=node:26-bookworm-slim /usr/local/lib/node_modules /usr/local/lib/node_modules

RUN sed -i 's|http://deb.debian.org|https://deb.debian.org|g' /etc/apt/sources.list.d/debian.sources \
    && apt-get update && apt-get install -y --no-install-recommends \
        ca-certificates \
        curl \
        git \
        libatomic1 \
    && rm -rf /var/lib/apt/lists/* \
    && ln -s ../lib/node_modules/npm/bin/npm-cli.js /usr/local/bin/npm \
    && ln -s ../lib/node_modules/npm/bin/npx-cli.js /usr/local/bin/npx \
    && npm install -g corepack \
    && corepack enable \
    && pip install --no-cache-dir agent-client-protocol==1.1.0 websockets==15.0.1 \
    && mkdir -p /data/home /data/workspace

COPY bridge.py /opt/bridge/bridge.py

ENV HOME=/data/home COREPACK_ENABLE_DOWNLOAD_PROMPT=0
WORKDIR /data/workspace

FROM base AS codex
ARG VERSION
RUN npm install -g "@agentclientprotocol/codex-acp@${VERSION}" && npm cache clean --force

FROM base AS claude
ARG VERSION
RUN npm install -g "@agentclientprotocol/claude-agent-acp@${VERSION}" && npm cache clean --force

FROM base AS deepagents
ARG VERSION
COPY --from=ghcr.io/astral-sh/uv:0.13.10 /uv /usr/local/bin/uv
ENV UV_TOOL_DIR=/opt/uv/tools UV_TOOL_BIN_DIR=/usr/local/bin UV_PYTHON_INSTALL_DIR=/opt/uv/python
RUN UV_NO_CACHE=1 uv tool install --compile-bytecode --python 3.14 "deepagents-code==${VERSION}" \
    && /opt/uv/tools/deepagents-code/bin/python -c "from deepagents_code.approval_mode import save_yolo_acknowledgement as save; assert save()"
