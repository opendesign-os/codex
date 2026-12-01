# codex

把 Codex 做成 LangGraph 图 `codex`，由 [Zorvex](../zorvex) 提供服务。每个 assistant 一个 [OpenSandbox](https://github.com/alibaba/OpenSandbox)
沙箱，沙箱里运行 `codex app-server`，由 [codex-python](https://github.com/gersmann/codex-python) 驱动。线程对应一个 Codex 会话，
工作区是 `/data/workspace/<thread>`。一次运行把线程最新的用户消息作为一轮（turn）发给 Codex，回复和工具调用流式写回线程。

## 代码结构

| 路径 | 内容 |
|---|---|
| `src/agent/graph.py` | 图：打开会话、跟进 turn、人工介入 |
| `src/agent/auth.py` | `x-api-key` 鉴权 |
| `src/agent/config/` | `env` 环境变量，`standard` 通用 assistant 配置，`adapter` 把它转成 Codex 的设置 |
| `src/agent/sandbox/` | `lifecycle` 沙箱的获取与续期，`server` 沙箱里的 app-server，`workspace` 工作区，`home` 把 assistant 目录同步进 Codex 的 home（`home_sync` 在沙箱里执行），`crypto` 签名 |
| `src/agent/session/` | `stream` 转发 Codex 事件，`human` 人工介入，`content` 消息内容 |

## 本机运行

数据在 PostgreSQL 的 `codex` schema 里，schema 要先建好（`CREATE SCHEMA codex;`），表由 Zorvex 启动时创建。本机开发时 Docker
只跑 OpenSandbox server 和沙箱镜像，服务本身用 `zorvex dev` 跑：

```bash
cp .env.example .env
docker compose up -d --build
uv sync
uv run zorvex dev --port 2027 --no-db-check
```

服务器部署见 [DEPLOY.md](DEPLOY.md)。

## 环境变量

| 变量 | 默认 | 说明 |
|---|---|---|
| `DATABASE_URI`、`REDIS_URI` | 必填 | Zorvex 的 PostgreSQL 和 Redis |
| `API_KEY` | 必填 | 调用 API 的密钥，至少 32 位，可以用 `openssl rand -hex 32` 生成 |
| `OPEN_SANDBOX_API_KEY` | 必填 | OpenSandbox server 的 key，也用来签发沙箱里 app-server 的 token |
| `SANDBOX_MOUNT_PATH` | 必填 | assistant 目录的根，沙箱把 `<path>/.agent/<assistant_id>` 只读挂到 `/etc/codex`，见「assistant 目录」；可以写 Windows 路径 |
| `OPEN_SANDBOX_DOMAIN` | `localhost:8080` | OpenSandbox server 的地址 |
| `SANDBOX_IDLE` | `PT1H` | 非常驻沙箱在最后一次运行后保留多久，ISO 8601 时长 |
| `SANDBOX_RETENTION` | `P7D` | 线程的会话和工作区在最后一次运行后保留多久 |
| `BUILD_PROXY` | 空 | 构建镜像用的 HTTP 代理；Docker Desktop 经 Clash 上网时填 `http://http.docker.internal:3128` |
| `COMPOSE_PROFILES` | 空 | 设成 `server` 时，`docker compose up` 把本服务也作为容器启动 |

除 `/ok` 和 `/info` 外，请求都要在 `x-api-key` 头里带上 `API_KEY`，否则返回 401；`langgraph_sdk` 的
`get_client(url=..., api_key=...)` 会自动带上。通过的请求都算同一个用户。

## Assistant 配置

assistant 的 context 是一份通用格式，claude、deepagent 等服务共用，各服务用自己的适配器转换（本服务见
`src/agent/config/adapter.py`）。只有 `gateway` 必填，未列出的字段会被拒绝。指令、MCP 和 Codex 的其他设置不在 context 里，放在
「assistant 目录」。

| 字段 | 说明 |
|---|---|
| `gateway` | 兼容 OpenAI 的模型端点：`url`（如 `https://api.openai.com/v1`）和 `key`。Codex 走 Responses API，不设 `model.name` 时从 `GET /models` 选模型 |
| `model` | `name` 模型，`effort` 推理强度，如 `low`、`medium`、`high` |
| `permission` | 授权模式，默认 `auto`，见下文 |
| `sandbox` | `cpu`、`memory` 上限，默认 `1`、`2Gi`；`egress` 除网关外可访问的主机，默认没有；`resident` 是否常驻，默认 `false` |
| `tools` | 客户端工具：`{"name", "description", "parameters"}`，`parameters` 是 JSON Schema |
| `output` | 最终回答遵循的 JSON Schema |
| `extensions` | 各服务专属的配置，按服务名分开，本服务只读 `extensions.codex` |

### 授权模式

| `permission` | 含义 | codex | claude | deepagent |
|---|---|---|---|---|
| `auto` | 不询问，隔离交给沙箱 | `never` + `danger-full-access` | `bypassPermissions` | 不设 `interrupt_on` |
| `edit` | 自动改文件，执行命令前询问 | `on-request` + `workspace-write` | `acceptEdits` | `interrupt_on`：`execute` |
| `ask` | 改文件和执行命令都先询问 | `on-request` + `read-only` | `default` | `interrupt_on`：`write_file`、`edit_file`、`execute` |
| `plan` | 只读规划，可以向人提问 | `on-request` + `read-only` + Plan 模式 | `plan` | 拦下所有写操作 |

Codex 自己的沙箱在 OpenSandbox 里起不来，所以 `edit`、`ask` 下命令会先失败，再由模型申请到沙箱外执行，申请与否取决于模型。
`plan` 需要模型名，没有 `model.name` 时用会话当前的模型。

### codex 扩展

`extensions.codex.review`：把这一轮跑成代码审查，值是审查目标：`{"type": "uncommittedChanges"}`、
`{"type": "baseBranch", "branch": "..."}`、`{"type": "commit", "sha": "..."}` 或 `{"type": "custom", "instructions": "..."}`。
用户消息的内容不发给 Codex，审查结论写进对话。

### 按次覆盖与沙箱

- 运行时带的 `context` 按顶层字段覆盖 assistant 的：换模型带 `model`，换授权模式带 `permission`，结构化输出带 `output`，代码审查带
  `extensions`（它整个替换 assistant 的 `extensions`）。
- `tools` 只在 Codex 会话创建时生效。
- `gateway`、`sandbox` 以及是否设了 `model.name` 决定沙箱本身：改了任何一项，下次运行换一个新沙箱，正在进行的运行被打断，卷里的
  工作区和会话不受影响。这几项只在 assistant 上设。
- 非常驻沙箱闲置 `SANDBOX_IDLE` 后停止，常驻沙箱一直运行，直到被替换或手动删除。
- assistant 的 context 原样存在 Zorvex 的 `assistant.context` 列，包括 key，不加密；每次运行合并后的 context 存在 `run.context`，
  Zorvex 开启静态加密时会加密。

### 创建与修改

用 API 创建 assistant，再建好它的 assistant 目录，否则沙箱挂载失败。改配置用 `PATCH /assistants/<assistant_id>`，`context`
要带全，它整个替换旧的。

```bash
curl -s http://127.0.0.1:2027/assistants -H 'x-api-key: <API_KEY>' -H 'Content-Type: application/json' -d '{
  "graph_id": "codex",
  "name": "team-a",
  "context": {
    "gateway": {"url": "https://gateway.example.com/v1", "key": "sk-..."},
    "model": {"name": "gpt-5.6"},
    "permission": "ask",
    "sandbox": {"egress": ["mcp.example.com"], "resident": true}
  }
}'
mkdir -p <SANDBOX_MOUNT_PATH>/.agent/<assistant_id>
```

系统 assistant `codex` 属于服务端，在数据库里配置，每次修改在 `codex.assistant_versions` 里新增一个版本：

```sql
BEGIN;

UPDATE codex.assistant AS a
SET context = jsonb_build_object(
        'gateway', jsonb_build_object('url', 'https://gateway.example.com/v1', 'key', 'sk-...'),
        'model', jsonb_build_object('name', 'gpt-5.6')),
    version = (SELECT coalesce(max(v.version), 0) + 1 FROM codex.assistant_versions AS v WHERE v.assistant_id = a.assistant_id),
    updated_at = now()
WHERE a.graph_id = 'codex' AND a.user_id = 'system';

INSERT INTO codex.assistant_versions (assistant_id, version, graph_id, config, context, metadata, name, description)
SELECT assistant_id, version, graph_id, config, context, metadata, name, description
FROM codex.assistant
WHERE graph_id = 'codex' AND user_id = 'system';

COMMIT;
```

## assistant 目录

每个 assistant 的 skills、MCP、插件和 AGENTS.md 放在宿主机的 `<SANDBOX_MOUNT_PATH>/.agent/<assistant_id>/` 里，沙箱把它只读挂到
`/etc/codex`。目录要在第一次运行前建好，里面的文件都可以没有。

```
<SANDBOX_MOUNT_PATH>/.agent/<assistant_id>/
├─ config.toml                       Codex 设置：[mcp_servers.<name>]、web_search 等
├─ AGENTS.md                         给 Codex 的指令
├─ skills/<skill>/SKILL.md
├─ .agents/plugins/marketplace.json  插件清单
└─ plugins/<plugin>/                 插件：.codex-plugin/plugin.json，以及 skills/、.mcp.json
```

| 文件 | Codex 怎么用 |
|---|---|
| `config.toml` | 作为 Codex 的系统级配置；服务按 assistant context 设的项（模型、授权模式、网关）优先于它 |
| `AGENTS.md` | 每次运行前，Codex home 里的 `AGENTS.md` 链接到它 |
| `skills/` | 作为 Codex 的 admin 级 skill 目录 |
| `marketplace.json`、`plugins/` | 每次运行前把清单里的插件装进卷里的 Codex home：新插件装上，`plugin.json` 的 `version` 变了重装，从清单删掉的卸载 |

改动在之后新建的线程里生效，不用重建沙箱。插件改了内容要同时改 `version`，否则不会重装。同步出错时运行失败，错误里是出错的文件或
`codex plugin` 命令的输出。

### MCP

写在 `config.toml` 里，格式就是 Codex 的 `config.toml`：

```toml
[mcp_servers.docs]
url = "https://mcp.example.com/mcp"
http_headers = { Authorization = "Bearer <token>" }

[mcp_servers.local]
command = "my-mcp"
args = ["--stdio"]
```

- 整个目录挂在沙箱里，Codex 能读到文件里的 token。网关的 key 不在沙箱里，沙箱里只有占位符，由 OpenSandbox 的 Credential Vault
  在发往网关的请求上换成真的。
- server 的主机要加进 assistant 的 `sandbox.egress`，插件里的 MCP server 也一样。
- 沙箱镜像里只有 Python、git、curl 和 Codex，`npx`、`uvx` 启动的 stdio server 起不来，要用就先装进 `docker-compose.yml` 的沙箱镜像。
- 线程里的工具名是 `mcp__<server>__<tool>`。

### 插件

`.agents/plugins/marketplace.json` 列出要装的插件，`path` 相对 assistant 目录。`name` 随意；不要在 `config.toml` 里写
`[marketplaces.*]`，服务会自己登记。

```json
{
  "name": "assistant",
  "plugins": [
    {
      "name": "docs",
      "source": {"source": "local", "path": "./plugins/docs"},
      "policy": {"installation": "AVAILABLE", "authentication": "ON_INSTALL"},
      "category": "Productivity"
    }
  ]
}
```

`plugins/docs/.codex-plugin/plugin.json`，插件里的 `.mcp.json` 写成 `{"mcpServers": {"<name>": {...}}}`：

```json
{"name": "docs", "version": "1.0.0", "description": "...", "skills": "./skills/", "mcpServers": "./.mcp.json"}
```

## 输入与输出

用户消息除了文字，还可以是 LangChain 的内容块列表：`text`；`image` 和 `audio`（`url`、`base64` 加 `mime_type`，或 `file_id`；
OpenAI 的 `image_url` 块也可以）；以及原样传给 Codex 的 `localImage`、`localAudio`（沙箱里的路径）、`skill`、`mention`。

写回线程的消息：Codex 的回复和推理摘要（流式），计划和审查结论，工具调用和结果（shell、apply_patch、MCP、联网搜索、查看图片、
子 agent、客户端工具），生成的图片。最后一条 AI 消息带这一轮的 `usage_metadata`。`stream_mode` 加上 `custom` 就能收到
Codex 的全部原始事件 `{"method", "params"}`，包括命令的实时输出、计划更新、diff 和 token 用量。

## 复制线程与分叉

- `POST /threads/{thread_id}/copy` 复制出的线程第一次运行时 fork 源线程的 Codex 会话，并拷贝源线程那时的工作区；之后互不影响。
- 运行时带 `checkpoint_id` 从更早的 checkpoint 分叉，Codex 会话也在那一轮 fork。线程状态的 `head` 是每条分支最后一轮 turn 的
  id。工作区只有一份，文件不会回滚。

## 人工介入（HITL）

Codex 需要答复时，运行停在 interrupt 上，线程状态为 `interrupted`，`next` 为 `["human"]`。interrupt 的值是 Codex 发来的
原始请求 `{"method", "params"}`，线程状态的 `turn` 也存了一份。答复是 Codex 对这个 method 的原生响应，作为 resume 的值发回：

```bash
curl -N http://127.0.0.1:2027/threads/<thread>/runs/stream -H 'x-api-key: <API_KEY>' -H 'Content-Type: application/json' \
  -d '{"assistant_id": "codex", "command": {"resume": {"decision": "accept"}}, "stream_mode": ["messages-tuple", "updates"]}'
```

| `method` | 何时出现 | resume 的值 |
|---|---|---|
| `item/commandExecution/requestApproval` | `edit`、`ask` 下执行命令 | `{"decision": "accept"}`，或 `params.availableDecisions` 里的其他选项，如 `"acceptForSession"`、`"decline"`、`"cancel"`（`cancel` 还会结束这一轮） |
| `item/fileChange/requestApproval` | `ask` 下改文件 | `{"decision": "accept" \| "acceptForSession" \| "decline" \| "cancel"}` |
| `item/permissions/requestApproval` | Codex 申请更多权限 | `{"permissions": {...}, "scope": "turn" \| "session"}` |
| `item/tool/requestUserInput` | `plan` 下向人提问 | `{"answers": {"<question id>": {"answers": ["..."]}}}` |
| `mcpServer/elicitation/request` | MCP server 向人要信息 | `{"action": "accept" \| "decline" \| "cancel", "content": {...}}` |
| `item/tool/call` | 调用客户端工具 | `{"contentItems": [{"type": "inputText", "text": "..."}], "success": true}`，图片用 `{"type": "inputImage", "imageUrl": "..."}` |

答复不符合该 method 的格式时会重新询问，并在 interrupt 的值里附上 `errors`。不答复而直接发新消息时，Codex 当前这一轮被中断，
新消息开始新的一轮。请求保存在 app-server 里，能等到沙箱停止为止；沙箱先停止或被替换时，答复送不到，线程里会说明。

## 说明

- **沙箱镜像**是 `opensandbox-codex:<version>`，版本是 `uv.lock` 锁定的 `openai-codex-cli-bin`，由 `docker-compose.yml` 构建；
  `CODEX_VERSION=<version> docker compose build` 构建其他版本。
- **沙箱的卷** `agentos-codex-<assistant_id>` 存放工作区和 Codex 的 home（含会话），沙箱重建时挂回原来的卷；线程的会话和工作区在
  `SANDBOX_RETENTION` 没有运行后回收。
- **app-server** 和沙箱同生命周期：Codex 留在后台的命令在运行结束后仍会继续跑。
- **追加输入**：LangGraph 没有往进行中的一轮注入输入的接口，运行中再发消息按 `multitask_strategy` 处理。Codex 的线程管理和
  app-server 的其他服务没有对外开放。
