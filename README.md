# codex

Codex、Claude Code 和 Deep Agents Code 经 [ACP](https://agentclientprotocol.com) 接入，做成三个 LangGraph 图 `codex`、`claude`、
`deepagents`，由 [Zorvex](https://github.com/opendesign-os/zorvex) 提供服务，对外是同一套接口。

- 每个 assistant 一个 [OpenSandbox](https://github.com/opensandbox-group/OpenSandbox) 沙箱，镜像按 `graph_id` 选；每个线程一个
  ACP 会话，工作区是 `/data/workspace/<thread>`。
- 沙箱里的 bridge 为每个线程拉起一个 ACP agent，服务用 ACP 的 Python SDK 经 WebSocket 连上去。会话、进行中的一轮和等待答复的
  请求都留在沙箱里，运行结束、worker 重试或人工介入都不会打断它们。

## 结构

| 路径 | 职责 |
|---|---|
| `src/agent/graph.py`、`api.py`、`auth.py` | 图、文件接口、鉴权 |
| `src/agent/config/` | 环境变量和 assistant 的 context 格式 |
| `src/agent/adapters/` | 每个 harness 一个适配器：镜像、环境变量、启动命令、会话设置、补全生成的配置 |
| `src/agent/files/` | assistant 的文件：校验后替换，用 rulesync 生成各 harness 的配置 |
| `src/agent/sandbox/` | 沙箱的获取和续期、凭据、到 bridge 的连接、工作区 |
| `src/agent/session/` | ACP 客户端：会话、消息转换、人工介入、客户端工具 |
| `bridge/` | 沙箱里的 bridge 和沙箱镜像 |

## 本机运行

数据在 PostgreSQL 的 `codex` schema 里（`CREATE SCHEMA codex;`），表由 Zorvex 启动时创建。Docker 跑 OpenSandbox server 和沙箱镜像，
服务用 `zorvex dev` 跑；Python 依赖由 `uv` 装，rulesync 由 `npm ci` 按 `package-lock.json` 装进项目的 `node_modules`：

```bash
cp .env.example .env    # 按「环境变量」填好
docker compose up -d --build --wait
uv sync
npm ci
uv run zorvex dev --port 2027 --no-db-check
```

服务器部署见 [DEPLOY.md](DEPLOY.md)。

## 环境变量

| 变量 | 默认 | 说明 |
|---|---|---|
| `DATABASE_URI`、`REDIS_URI` | 必填 | Zorvex 的 PostgreSQL 和 Redis |
| `API_KEY` | 必填 | 调用 API 的密钥，至少 32 位，请求头 `x-api-key` 带上它 |
| `OPEN_SANDBOX_API_KEY` | 必填 | OpenSandbox server 的 key，也用来签发 bridge 的 token |
| `SANDBOX_MOUNT_PATH` | 必填 | 共享磁盘的根，见「Agent 配置」；服务跑在容器里时必须是宿主机上的 Linux 绝对路径 |
| `OPEN_SANDBOX_DOMAIN` | `localhost:8080` | OpenSandbox server 的地址 |
| `SANDBOX_IDLE` | `PT1H` | 非常驻沙箱在最后一次运行后保留多久，ISO 8601 时长 |
| `BUILD_PROXY` | 空 | 构建镜像用的 HTTP 代理 |
| `COMPOSE_PROFILES` | 空 | 设成 `server` 时，`docker compose up` 把本服务也作为容器启动 |

## Assistant

context 是服务配置和所有密钥，按 `src/agent/config/standard.py` 校验，未列出的字段会被拒绝：

| 字段 | 说明 |
|---|---|
| `gateway` | `url`、`key`、`protocol`。codex 只用 `openai`（Responses API，`url` 到 `/v1`），claude 只用 `anthropic`（`url` 不带 `/v1`），deepagents 两种都行，默认 `openai`。端口必须是 443 或 80（见「凭据」）；网关在本机时主机写 `host.docker.internal` |
| `model` | `name`、`effort`。codex 不设 `name` 时从网关的 `GET /models` 选；deepagents 必须设 `name`，不支持 `effort` |
| `permission` | `auto`（默认）、`edit`、`ask`、`plan`，见下表 |
| `sandbox` | `cpu`、`memory`，默认 `2`、`4Gi`；`egress` 出网白名单，不设时不限制；`resident` 是否常驻；`env` 普通环境变量；`secrets`、`git` 见「凭据」 |
| `tools` | 客户端工具 `{"name", "description", "parameters"}`，由人答复结果；deepagents 不支持 |
| `output` | 最终回答的 JSON Schema，作为指令追加在用户消息后，服务不校验 |
| `extensions` | 按图名分开的原生配置：合并进 codex 的 `~/.codex/config.toml`、claude 的 `~/.claude/settings.json`、deepagents 的 `~/.deepagents/config.toml` |

| `permission` | codex（mode） | claude（mode） | deepagents |
|---|---|---|---|
| `auto` | `agent-full-access` | `bypassPermissions` | `--yolo` |
| `edit` | `agent`（只在判断有风险时询问） | `acceptEdits` | 逐项询问 |
| `ask` | `read-only` | `default` | 逐项询问 |
| `plan` | `read-only` + 协作模式 `plan` | `plan` | 不支持 |

codex 自带的沙箱（bubblewrap）在 OpenSandbox 里起不来，所以 `edit`、`ask`、`plan` 下命令会先失败，再由模型决定是否申请到沙箱外执行，这时才询问。

运行时带的 `context` 只能覆盖 `model`、`permission`、`output`，带 `gateway`、`sandbox`、`extensions` 的运行和 cron 返回 403。

```bash
curl -s http://127.0.0.1:2027/assistants -H 'x-api-key: <API_KEY>' -H 'Content-Type: application/json' -d '{
  "graph_id": "claude",
  "context": {
    "gateway": {"url": "https://gateway.example.com", "key": "sk-...", "protocol": "anthropic"},
    "model": {"name": "claude-sonnet-4-5"},
    "permission": "ask"
  }
}'
```

改配置用 `PATCH /assistants/<assistant_id>`，`context` 整个替换。三个系统 assistant（`assistant_id` 直接写图名）不能用 API 改，服务启动时
自动创建；下面这条 SQL 不存在就创建、已存在就更新它们的 context，并各记一个新版本，执行前把网关、key 和模型换掉：

```sql
WITH input (assistant_id, graph_id, description, context) AS (
  VALUES
    ('f8f5e886-a5d1-5e80-8aab-644bfb974d07', 'codex',
     'Codex through codex-acp, in one OpenSandbox sandbox per assistant, an ACP session and workspace per thread',
     '{"gateway": {"url": "https://<OpenAI 兼容网关>/v1", "key": "<key>", "protocol": "openai"}, "model": {"name": "<模型>"}}'::jsonb),
    ('c8812d71-ac6b-520d-980f-ff1930047ec7', 'claude',
     'Claude Code through claude-agent-acp, in one OpenSandbox sandbox per assistant, an ACP session and workspace per thread',
     '{"gateway": {"url": "https://<Anthropic 兼容网关>", "key": "<key>", "protocol": "anthropic"}, "model": {"name": "<模型>"}}'::jsonb),
    ('b973adb2-a1d8-5807-9d58-01b52fdc5947', 'deepagents',
     'Deep Agents Code through dcode --acp, in one OpenSandbox sandbox per assistant, an ACP session and workspace per thread',
     '{"gateway": {"url": "https://<OpenAI 兼容网关>/v1", "key": "<key>", "protocol": "openai"}, "model": {"name": "<模型>"}}'::jsonb)
),
saved AS (
  INSERT INTO codex.assistant AS a (assistant_id, name, description, graph_id, context, user_id, metadata)
  SELECT assistant_id, graph_id, description, graph_id, context, 'system', '{"created_by": "system"}'::jsonb
  FROM input
  ON CONFLICT (assistant_id) DO UPDATE
  SET context = excluded.context,
      version = (SELECT coalesce(max(v.version), a.version) + 1 FROM codex.assistant_versions AS v WHERE v.assistant_id = a.assistant_id),
      updated_at = now()
  RETURNING a.assistant_id, a.version, a.graph_id, a.config, a.context, a.metadata, a.name, a.description
)
INSERT INTO codex.assistant_versions (assistant_id, version, graph_id, config, context, metadata, name, description)
SELECT assistant_id, version, graph_id, config, context, metadata, name, description FROM saved;
```

## 沙箱

- **镜像**：`docker-compose.yml` 用 `bridge/Dockerfile` 构建 `opensandbox-codex:2.12.1`（codex-acp）、`opensandbox-claude:0.114.0`
  （claude-agent-acp）、`opensandbox-deepagents:0.2.16`（deepagents-code），都带 Python、Node.js 26、corepack、git 和 bridge。
  标签是 agent 的版本，和各适配器的 `VERSION` 一致；改了 bridge 要重新构建。
- **网络**：默认不限制出网。设了 `sandbox.egress` 就只允许列出的主机，以及网关、`secrets` 的 `hosts` 和 `git` 的主机；`[]` 表示只允许这几类。
- **agent 进程**：每个线程一个，两次运行之间保留，闲置 15 分钟且没有等待答复的请求时回收；它的命令行或生成的配置变了，下次运行重启。
- **数据**：工作区和会话在沙箱里，沙箱停止或被替换时删除，之后线程从新会话开始，第一轮带上之前的对话。
- **替换**：`graph_id`、`gateway`、`sandbox`、`SANDBOX_MOUNT_PATH` 或镜像变了，下次运行换新沙箱。非常驻沙箱闲置 `SANDBOX_IDLE` 后停止。

### 凭据

密钥不进沙箱：沙箱里是占位符，OpenSandbox 的 Credential Vault 在发出的请求头里换成真值。凭据随 context 明文存在数据库里，要严格控制
数据库的访问和备份。

| 配置 | 作用 |
|---|---|
| `gateway.key` | 网关的密钥变量是占位符，发往网关的请求头里换成真值 |
| `sandbox.secrets` | `{"<变量名>": {"value", "hosts"}}`：沙箱里同名环境变量是占位符，发往 `hosts` 的请求头里换成真值 |
| `sandbox.git` | `{"<主机>": {"token", "username"}}`：发往该主机的请求带 `Authorization: Basic`；`username` 默认 `x-access-token`，GitLab 用 `oauth2` |

- 只有 80、443 端口的请求会被替换；`secrets` 的主机只认 HTTPS，网关是 `http://` 时也认 HTTP。
- git 只能走 HTTPS。

## Agent 配置

指令、MCP、skill、子 agent 和命令用 [rulesync](https://github.com/dyoshikawa/rulesync) 的源格式（版本锁定在 `package.json`），三个 harness 共用一份，
经文件接口上传到共享磁盘：

```
<SANDBOX_MOUNT_PATH>/assistants/<assistant_id>/
├─ files/                 源文件：rules/*.md、skills/<skill>/...、subagents/*.md、commands/*.md、mcp.jsonc、hooks.jsonc、permissions.jsonc
├─ codex/                 生成的配置，每个版本一个目录，current 指向当前版本
├─ claude/
└─ deepagents/
```

- 每次运行前按 `files/` 和 context 为当前 harness 生成一份 HOME 结构的配置，内容不变时跳过。沙箱把它只读挂到 `/etc/agent/home`，
  bridge 拉起 agent 前复制进 HOME。改动在每个线程的下一次运行生效。备份只需要 `files/` 和数据库。
- 各 harness 的差异由 rulesync 处理，某个 harness 不支持的功能（如 deepagents 的命令）生成时跳过。
- `mcp.jsonc` 里的密钥只写 `${变量名}`，也可以写 `${变量名:-默认值}` 或拼在其他文字里，变量要在 `sandbox.secrets` 或
  `sandbox.env` 里定义。
- `permissions.jsonc` 按命令和路径细化授权，`permission` 决定整体模式。`hooks.jsonc` 的命令在线程的工作区里执行，用内联命令或
  绝对路径。

| 方法 | 路径 | 作用 |
|---|---|---|
| `POST` | `/assistants/{assistant_id}/files` | 上传：`files` 可多个，`.zip`、`.tar`、`.tar.gz`、`.tgz` 会解压；`path` 是目标目录 |
| `GET` | `/assistants/{assistant_id}/files` | 列出，`path` 限定目录 |
| `GET` | `/assistants/{assistant_id}/files/{path}` | 下载 |
| `DELETE` | `/assistants/{assistant_id}/files/{path}` | 删除文件或目录 |

```bash
curl -s http://127.0.0.1:2027/assistants/<assistant_id>/files -H 'x-api-key: <API_KEY>' -F path=rules -F files=@overview.md
```

上传和删除先在副本上改，用 rulesync 为三个 harness 各生成一次做校验，通过才替换，否则返回 400 和原因。所以先在 context 里定义变量，
再上传引用它们的文件。

## 输入与输出

用户消息是文字或 LangChain 内容块（文字、图片）。线程里写回的消息格式和 harness 无关：

| 消息 | 格式 |
|---|---|
| 回复 | `AIMessage`，文字内容；最后一条带 `usage_metadata` |
| 推理 | `AIMessage`，内容是 `[{"type": "reasoning", "reasoning": "..."}]` |
| 工具调用 | `AIMessage.tool_calls`，`name` 是 ACP 的工具类别（`execute`、`read`、`edit`、`delete`、`move`、`search`、`fetch`、`think`），类别之外（如 MCP 工具）用工具自己的名字；`args` 按类别统一：`execute` 是 `{"command"}`，文件类是 `{"path"}`，`fetch` 是 `{"url"}`，`search` 是 `{"query"}` |
| 工具结果 | `ToolMessage`，`status` 为 `success` 或 `error`；内容是命令输出、文件修改的统一 diff 或 agent 返回的文字 |

`stream_mode` 加 `custom` 能收到 agent 原始的 ACP 更新 `{"sessionId", "update"}`。

- **复制线程**：第一次运行拷贝源线程的工作区并分叉会话（deepagents 不能分叉，新建会话并带上之前的对话）。
- **从 checkpoint 分叉**：新建会话，第一轮带上这条分支的对话。工作区只有一份，不回滚。

## 人工介入

需要答复时运行停在 interrupt 上。interrupt 的值是 LangChain 的 `HITLRequest`，resume 的值是 `HITLResponse`。工具审批的
`action_requests` 和消息里对应的工具调用同名同参数，`description` 是 LangChain 的默认格式（`Tool execution requires approval`，
附工具名和参数）：

| 场景 | `allowed_decisions` | 答复 |
|---|---|---|
| 执行工具前批准 | `approve`、`reject` | `{"decisions": [{"type": "approve"}]}` |
| 调用客户端工具 | `respond`、`reject` | `{"decisions": [{"type": "respond", "message": "<结果>"}]}` |
| agent 或 MCP 向人要信息 | `edit`、`reject` | `{"decisions": [{"type": "edit", "edited_action": {"name": "elicitation", "args": {...}}}]}`，`args` 按 `args_schema` 填 |

答复后这一轮在沙箱里接着跑，之前的输出重新流式发一遍，消息 id 不变。不答复而发新消息时，等待中的一轮被取消。

## 限制

- 运行中再发消息按 `multitask_strategy` 处理，不能往进行中的一轮追加输入。
- `output` 只是指令，模型可能不遵守。
- 工具结果的文字由 agent 生成，排版各不相同：codex 给原始输出，deepagents 和 claude 会加 Markdown。
- codex 用 Codex 模型表里没有的模型时，每一轮开头多一条 `Model metadata ... not found` 提示。
