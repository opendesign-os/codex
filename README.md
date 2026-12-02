# codex

把 Codex 做成 LangGraph 图 `codex`，由 [Zorvex](https://github.com/opendesign-os/zorvex) 提供服务。每个 assistant 一个
[OpenSandbox](https://github.com/opensandbox-group/OpenSandbox) 沙箱，里面运行由 [codex-python](https://github.com/gersmann/codex-python)
驱动的 `codex app-server`；每个线程是一个 Codex 会话，工作区是 `/data/workspace/<thread>`。一次运行把线程最新的用户消息作为一轮
（turn）发给 Codex，回复和工具调用流式写回线程。

## 代码结构

| 路径 | 内容 |
|---|---|
| `src/agent/graph.py` | 图：打开会话、跟进 turn、人工介入 |
| `src/agent/auth.py` | `x-api-key` 鉴权 |
| `src/agent/api.py` | 自定义接口：往 assistant 目录上传文件 |
| `src/agent/config/` | `env` 环境变量，`standard` 通用 assistant 配置，`adapter` 把它转成 Codex 的设置 |
| `src/agent/sandbox/` | `lifecycle` 沙箱的获取、续期和凭据，`server` 沙箱里的 app-server，`workspace` 工作区，`home` 把 assistant 目录同步进 Codex 的 home（`home_sync` 在沙箱里执行），`crypto` 签名 |
| `src/agent/session/` | `stream` 转发 Codex 事件，`human` 人工介入，`content` 消息内容 |

## 本机运行

数据在 PostgreSQL 的 `codex` schema 里，schema 要先建好（`CREATE SCHEMA codex;`），表由 Zorvex 启动时创建。本机开发时 Docker
只跑 OpenSandbox server 和沙箱镜像，服务本身用 `zorvex dev` 跑，`--no-db-check` 让它直接用 `DATABASE_URI` 的数据库：

```bash
cp .env.example .env    # 按「环境变量」填好
docker compose up -d --build
uv sync
uv run zorvex dev --port 2027 --no-db-check
```

再按「创建与修改」配置 assistant。服务器部署见 [DEPLOY.md](DEPLOY.md)。

## 环境变量

| 变量 | 默认 | 说明 |
|---|---|---|
| `DATABASE_URI`、`REDIS_URI` | 必填 | Zorvex 的 PostgreSQL 和 Redis |
| `API_KEY` | 必填 | 调用 API 的密钥，至少 32 位，可以用 `openssl rand -hex 32` 生成 |
| `OPEN_SANDBOX_API_KEY` | 必填 | OpenSandbox server 的 key，也用来签发沙箱里 app-server 的 token |
| `SANDBOX_MOUNT_PATH` | 必填 | assistant 目录的根，见「Codex 配置」。本机用 `zorvex dev` 跑时可以写 Windows 路径；服务跑在容器里（`COMPOSE_PROFILES=server`）时必须是宿主机上的 Linux 绝对路径，见 [DEPLOY.md](DEPLOY.md) |
| `OPEN_SANDBOX_DOMAIN` | `localhost:8080` | OpenSandbox server 的地址 |
| `SANDBOX_IDLE` | `PT1H` | 非常驻沙箱在最后一次运行后保留多久，ISO 8601 时长 |
| `BUILD_PROXY` | 空 | 构建镜像用的 HTTP 代理；Docker Desktop 经 Clash 上网时填 `http://http.docker.internal:3128` |
| `COMPOSE_PROFILES` | 空 | 设成 `server` 时，`docker compose up` 把本服务也作为容器启动 |

除 `/ok` 和 `/info` 外，请求都要在 `x-api-key` 头里带上 `API_KEY`，否则返回 401；`langgraph_sdk` 的
`get_client(url=..., api_key=...)` 会自动带上。通过的请求都算同一个用户。

## Assistant 配置

assistant 的 context 是 claude、deepagent 等服务共用的通用格式，各服务用自己的适配器转换（本服务是
`src/agent/config/adapter.py`）。只有 `gateway` 必填，未列出的字段会被拒绝。配置放在 context 而不是 `config.configurable`：context
按 `Assistant` 模型校验后交给图，`configurable` 不校验，还带着 `thread_id` 等服务端的键。指令、MCP 等 Codex 自己的设置不在 context
里，见「Codex 配置」。

| 字段 | 说明 |
|---|---|
| `gateway` | 兼容 OpenAI 的模型端点：`url`（如 `https://api.openai.com/v1`）和 `key`。Codex 走 Responses API，不设 `model.name` 时从 `GET /models` 选模型 |
| `model` | `name` 模型，`effort` 推理强度，如 `low`、`medium`、`high` |
| `permission` | 授权模式，默认 `auto`，见下文 |
| `sandbox` | `cpu`、`memory` 上限，默认 `2`、`4Gi`；`egress` 除网关外可访问的主机，默认没有；`resident` 是否常驻，默认 `false`；`secrets`、`git` 见「凭据」 |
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

Codex 自带的沙箱在 OpenSandbox 里起不来，所以 `edit`、`ask` 下命令会先失败，再由模型决定是否申请到沙箱外执行。`plan` 需要模型名，
没设 `model.name` 时用会话当前的模型。

### codex 扩展

`extensions.codex.review`：把这一轮跑成代码审查，值是审查目标：`{"type": "uncommittedChanges"}`、
`{"type": "baseBranch", "branch": "..."}`、`{"type": "commit", "sha": "..."}` 或 `{"type": "custom", "instructions": "..."}`。
用户消息的内容不发给 Codex，审查结论写进对话。

### 按次覆盖

- 运行时带的 `context` 按顶层字段覆盖 assistant 的：换模型带 `model`，换授权模式带 `permission`，结构化输出带 `output`，代码审查带
  `extensions`（它整个替换 assistant 的 `extensions`）。
- `gateway` 和 `sandbox` 决定沙箱本身，只在 assistant 上设，见「沙箱」。
- `tools` 只在 Codex 会话创建时生效。

### 创建与修改

用 API 创建 assistant，再用「文件上传」的接口往它的 assistant 目录放文件。改配置用 `PATCH /assistants/<assistant_id>`，`context`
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
```

系统 assistant `codex` 属于服务端，不能用 API 改，在数据库里配置；它的 id 由图名派生，固定是
`f8f5e886-a5d1-5e80-8aab-644bfb974d07`。每次修改在 `codex.assistant_versions` 里新增一个版本：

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

## 沙箱

- **镜像**是 `opensandbox-codex:<version>`，由 `docker-compose.yml` 构建，里面有 Python、Node.js 26（npm，pnpm 和 yarn 由 corepack
  按项目的 `packageManager` 提供）、git、curl 和 Codex。`<version>` 是 `uv.lock` 锁定的 `openai-codex-cli-bin` 版本，
  `docker-compose.yml` 里 `CODEX_VERSION` 的默认值要和它一致。
- **装依赖**：源的主机要加进 `sandbox.egress`，如 npm、pnpm 用的 `registry.npmjs.org`，yarn 2 及以上的 `repo.yarnpkg.com`，pip 用的
  `pypi.org` 和 `files.pythonhosted.org`。没有编译工具，要现场编译的原生依赖装不上。
- **内存**：Codex 自己约 0.3 GiB，其余看任务。模板规模的项目「装依赖 + 构建」实测峰值：Next.js 约 0.7 GiB，Vite 约 0.3 GiB，3 个
  Next.js 加 1 个 Vite 同时进行约 2 GiB。真实项目依赖更多，按每个同时进行的项目 1 GiB 以上估算，`cpu` 也相应调大。内存耗尽时内核
  可能杀掉 app-server，沙箱随之退出，工作区和会话丢失。
- **数据**：只有 assistant 目录持久。工作区和 Codex 的 home（含会话）在沙箱自己的文件系统里，沙箱停止或被替换时一起删除，之后线程
  从新的工作区和会话开始。
- **停止**：非常驻沙箱闲置 `SANDBOX_IDLE` 后停止，下次运行时重建；常驻沙箱一直运行，直到被替换或手动删除。
- **替换**：`gateway`、`sandbox`、是否设了 `model.name`、`SANDBOX_MOUNT_PATH` 或 Codex 版本变了，下次运行换一个新沙箱：正在进行的
  运行被打断，等待答复的请求丢失。
- **app-server** 和沙箱同生命周期：Codex 留在后台的命令在运行结束后仍会继续跑。

### 凭据

密钥不进沙箱：沙箱里只有占位符，OpenSandbox 的 Credential Vault 在发出的请求上换成真值或加上认证头，Codex 读不到。凭据跟着
assistant 走：一个 assistant 一个沙箱、一套凭据，它的所有线程共用；沙箱拿不到宿主机的 git 配置和凭据。凭据随 assistant 的 context
以明文存在数据库里，数据库的访问权限和备份要严格控制。

| 配置 | 作用 |
|---|---|
| `gateway.key` | 发往网关的请求带上 `Authorization: Bearer <key>` |
| `sandbox.secrets` | 每项在沙箱里是同名环境变量，值是占位符；发往它的 `hosts` 的请求头里出现占位符时换成真值，见「MCP」 |
| `sandbox.git` | 按主机名配，发往该主机的请求都带上 `Authorization: Basic <username:token>`；git 直接用 `https://` 地址，不带凭据 |

```json
{
  "sandbox": {
    "git": {
      "github.com": {"token": "<token>"},
      "gitlab.example.com": {"username": "oauth2", "token": "<token>"}
    }
  }
}
```

- `secrets` 的 `hosts` 和 `git` 的主机自动放行，不用写进 `egress`。两者只作用于 443 端口的 HTTPS，占位符只换请求头里的，URL 和
  请求体里的不换。
- `username` 默认 `x-access-token`，GitHub 的个人 token 和 App token 都用它；GitLab 用 `oauth2`，Bitbucket 用 `x-token-auth`。
- git 只能走 HTTPS，SSH 地址（`git@github.com:...`）用不了。要在 `AGENTS.md` 里让 Codex 用 HTTPS 地址，提交用的 `user.name`、
  `user.email` 也写在那里。token 失效时，这个主机上的公开仓库也拉不下来。

## Codex 配置

Codex 自己的设置按 assistant 放在共享磁盘上的 assistant 目录 `<SANDBOX_MOUNT_PATH>/.agent/<assistant_id>/` 里，用「文件上传」
放进去。沙箱把这个目录挂到 `/etc/codex`，Codex 可以读写，也能在对话里自己装插件、加 skill（见「让 Codex 自己改」）。里面的文件都
可以没有：

```
<SANDBOX_MOUNT_PATH>/.agent/<assistant_id>/
├─ config.toml                       Codex 设置：MCP、子 agent 等
├─ AGENTS.md                         给 Codex 的指令
├─ skills/<skill>/SKILL.md           skill
├─ .agents/plugins/marketplace.json  插件清单
└─ plugins/<plugin>/                 插件：.codex-plugin/plugin.json，以及 skills/、.mcp.json
```

| 文件 | Codex 怎么用 |
|---|---|
| `config.toml` | 作为 Codex 的系统级配置，见下文 |
| `AGENTS.md` | 每次运行前，Codex home 里的 `AGENTS.md` 链接到它，作为这个 assistant 所有会话的指令 |
| `skills/` | 作为 admin 级 skill，和 Codex 自带的 skill 一起供模型选用 |
| `marketplace.json`、`plugins/` | 每次运行前把清单里的插件装进 Codex 的 home：新插件装上，`plugin.json` 的 `version` 变了重装，从清单删掉的卸载 |

改动在之后新建的线程里生效，不用重建沙箱；插件改了内容要同时改 `plugin.json` 的 `version`，否则不会重装。同步出错的部分会跳过，
运行照常进行，线程里多一条 `Skipped while syncing the assistant directory` 消息列出问题：`marketplace.json` 读不出来时插件保持原样，
某个插件的 `plugin.json` 读不出来时保留已装的版本。目录不存在时 Docker 会在宿主机上建一个空目录挂进去，不报错（Linux 上属 root）。

### config.toml

格式就是 Codex 的 `config.toml`，版本见「沙箱」。模型、网关和授权由 assistant 的 context 决定，这些键写了也不生效：
`model`、`model_provider`、`model_providers`、`model_reasoning_effort`、`approval_policy`、`sandbox_mode`；`[marketplaces.*]` 由服务
登记插件时写入，也不要写。常用的项：

| 项 | 作用 |
|---|---|
| `[mcp_servers.<name>]` | MCP server，见「MCP」 |
| `[features.multi_agent_v2]` | 子 agent，见「子 agent」 |
| `model_reasoning_summary` | 推理摘要：`auto`、`concise`、`detailed`、`none` |
| `model_verbosity` | 回答的详略：`low`、`medium`、`high` |
| `web_search` | 联网搜索：`disabled`、`cached`、`indexed`、`live`；由模型服务端执行，要网关支持 |
| `developer_instructions` | 作为 developer 消息加在每个会话里的指令；一般写进 `AGENTS.md` 就够了 |

```toml
model_reasoning_summary = "concise"

[mcp_servers.docs]
url = "https://mcp.example.com/mcp"
bearer_token_env_var = "DOCS_TOKEN"

[features.multi_agent_v2]
enabled = true
```

### skills

每个 skill 一个目录，`SKILL.md` 开头写 `name` 和 `description`，模型按描述决定什么时候用：

```markdown
---
name: release-notes
description: 根据 git 提交整理发布说明。
---

1. 用 git log 列出上次发布以来的提交。
2. 按新功能、修复、其他分组，写成 Markdown。
```

用户消息里也可以直接指定：`{"type": "skill", "name": "release-notes", "path": "/etc/codex/skills/release-notes/SKILL.md"}`。
插件自带的 skill 放在插件目录的 `skills/` 下，见「插件」。

### 让 Codex 自己改

Codex 写进 `/etc/codex` 的文件留在共享磁盘上，沙箱重建后还在，生效时机和上传的一样。Codex 不知道这些约定，要在 `AGENTS.md` 里
写明，比如：

```markdown
## 这个 assistant 的配置

- 配置目录是 /etc/codex，可以读写，改动在之后的新会话里生效。它不是 Codex home（~/.codex），不要把 CODEX_HOME 指向它。
- 装插件：插件放到 /etc/codex/plugins/<name>/，清单是 .codex-plugin/plugin.json，如
  {"name": "<name>", "version": "1.0.0", "description": "...", "skills": "./skills/"}，插件的 skill 放在它自己的 skills/ 下。
  再登记到 /etc/codex/.agents/plugins/marketplace.json，没有就新建：
  {"name": "assistant", "plugins": [{"name": "<name>", "source": {"source": "local", "path": "./plugins/<name>"}}]}
  path 必须是相对 /etc/codex 的路径，写绝对路径装不上。改了插件内容要升 version。
- 装完按原样运行这两条命令检查，报错就按报错改：
  codex plugin marketplace add /etc/codex
  codex plugin add <name>@<marketplace 的 name>
- 加 skill：放到 /etc/codex/skills/<name>/SKILL.md。不要装进 ~/.codex，那里随沙箱删除。
```

Codex 能改的是这个 assistant 的指令、MCP、插件和 skill，改动影响之后的所有会话；网页或 MCP 返回的内容里有提示注入时，也可能借
Codex 改动这些设置。

### MCP

写在 `config.toml` 里。token 不写进文件（整个目录挂在沙箱里，Codex 读得到），放进 `sandbox.secrets`（见「凭据」），文件里只写
环境变量名：

```toml
[mcp_servers.docs]
url = "https://mcp.example.com/mcp"
bearer_token_env_var = "DOCS_TOKEN"

[mcp_servers.search]
url = "https://search.example.com/mcp"
env_http_headers = { "X-Api-Key" = "SEARCH_KEY" }

[mcp_servers.local]
command = "my-mcp"
args = ["--stdio"]
env_vars = ["DOCS_TOKEN"]
```

```json
{
  "sandbox": {
    "secrets": {
      "DOCS_TOKEN": {"value": "<token>", "hosts": ["mcp.example.com"]},
      "SEARCH_KEY": {"value": "<key>", "hosts": ["search.example.com"]}
    }
  }
}
```

- `bearer_token_env_var` 发 `Authorization: Bearer <变量>`，变量没配时这个 server 起不来；`env_http_headers` 把变量放进指定的头，
  没配时不发这个头。stdio server 只拿得到 `env_vars` 列出的变量，它放进请求头发往 `hosts` 的占位符同样会被换成真值。
- 不在 `secrets` 的 `hosts` 里的 server 主机要加进 `sandbox.egress`，插件里的 MCP server 也一样。
- 用 `npx` 启动的 stdio server 首次运行要从 npm 下载，`registry.npmjs.org` 要在 `sandbox.egress` 里；镜像里没有 `uvx`。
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

`plugins/docs/.codex-plugin/plugin.json`：

```json
{"name": "docs", "version": "1.0.0", "description": "...", "skills": "./skills/", "mcpServers": "./.mcp.json"}
```

插件里的 `.mcp.json` 写成 `{"mcpServers": {"<name>": {...}}}`，server 的字段和 `config.toml` 的 `[mcp_servers.<name>]` 一样，token
同样只写 `sandbox.secrets` 里的变量名（见「MCP」）：

```json
{"mcpServers": {"docs": {"url": "https://mcp.example.com/mcp", "bearer_token_env_var": "DOCS_TOKEN"}}}
```

### 子 agent

Codex 自带子 agent：一轮里可以按中间结果派出多个子 agent 并行处理，等它们完成后汇总，一次运行就能拿到结果。默认只有用户明确要求
（如“每个文件派一个子 agent”）时才派；要让它按任务自动拆分，在 `config.toml` 里写：

```toml
[features.multi_agent_v2]
enabled = true
multi_agent_mode_hint_text = "用户的任务里有多个需要分别处理的条目（文件、链接、模块等）时，每个条目用 spawn_agent 派一个子 agent 并行处理；全部派出后用 wait_agent 统一等待，收齐结果后再汇总。"
```

- 子 agent 和主线程在同一个沙箱里，共用工作区、CPU 和内存；`max_concurrent_threads_per_session` 限制同时运行的个数。
- 线程里只有 `wait` 这类工具调用，子 agent 的派出、完成和过程目前不写进线程，也不在 `custom` 流里。
- 子 agent 继承授权模式，它发来的审批和提问服务目前不处理，`edit`、`ask`、`plan` 下会卡住；在 `auto` 下用。

## 文件上传

`POST /assistants/{assistant_id}/files` 往 assistant 目录上传文件，请求头带 `x-api-key`，用 multipart 表单：

| 字段 | 说明 |
|---|---|
| `files` | 要上传的文件，可以有多个。`.zip`、`.tar`、`.tar.gz`、`.tgz` 解压到目标目录，其他文件按文件名放进去；同名的覆盖 |
| `path` | 目标目录，相对 assistant 目录，默认是根 |

`assistant_id` 写 UUID（系统 assistant 的见「创建与修改」），文件按「Codex 配置」的结构放：

```bash
API=http://127.0.0.1:2027/assistants/<assistant_id>/files
KEY='x-api-key: <API_KEY>'

curl -s "$API" -H "$KEY" -F files=@AGENTS.md -F files=@config.toml           # 指令和设置
curl -s "$API" -H "$KEY" -F path=skills -F files=@release-notes.zip          # 压缩包里是 release-notes/SKILL.md
curl -s "$API" -H "$KEY" -F path=plugins -F files=@docs.tar.gz               # 压缩包里是 docs/.codex-plugin/plugin.json 等
curl -s "$API" -H "$KEY" -F path=.agents/plugins -F files=@marketplace.json  # 插件清单
```

成功时返回 201 和写入的文件，路径相对 assistant 目录：

```json
{"files": ["skills/release-notes/SKILL.md"]}
```

| 状态码 | 原因 |
|---|---|
| 400 | `path` 或压缩包里的条目超出 assistant 目录；tar 包里有设备文件或指向目录外的链接；压缩包损坏；文件名为空 |
| 401 | 没带或带错 `x-api-key` |
| 404 | assistant 不存在 |
| 413 | 一个压缩包解压后超过 1 GiB，或请求体超过 Zorvex 的上限 `HTTP_MAX_REQUEST_BODY_BYTES`（默认 300 MiB） |
| 422 | `assistant_id` 不是 UUID，或没有 `files` |

- 压缩包校验不过时一个文件都不写；同一请求里排在前面的文件已经写入。
- 生效时机见「Codex 配置」。接口只管写入，列出和删除文件要直接操作共享磁盘。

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
- 两者都要求源会话还在，也就是沙箱没有重建过；否则从新的会话开始。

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

## 限制

- **追加输入**：LangGraph 没有往进行中的一轮注入输入的接口，运行中再发消息按 `multitask_strategy` 处理。
- **未开放的服务**：Codex 的线程管理和 app-server 的其他服务没有对外开放。
