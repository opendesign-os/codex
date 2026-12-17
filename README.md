# codex

Codex、Claude Code 和 Deep Agents Code 经 [ACP](https://agentclientprotocol.com) 接入，做成三个 LangGraph 图 `codex`、`claude`、
`deepagents`，由 [Zorvex](https://github.com/opendesign-os/zorvex) 提供服务，对外是同一套接口。

- 每个 assistant 一个 [OpenSandbox](https://github.com/opensandbox-group/OpenSandbox) 沙箱，镜像按 `graph_id` 选；每个线程一个
  ACP 会话，工作区是 `/data/workspace/<thread>`。
- 沙箱里的 bridge 为每个线程拉起一个 agent，服务经 WebSocket 连上去。进行中的一轮和等待答复的请求都留在沙箱里，运行结束、
  worker 重试或人工介入都不会打断它们；会话存在共享磁盘上，沙箱重建后接着用。
- 服务自己提供的 MCP 服务器（改配置的 `rulesync`、客户端工具 `tools`）写进生成的配置：agent 用 `socat` 连 bridge 的本地 socket，
  bridge 把请求作为 ACP 的 `mcp/message` 经同一条连接交给服务。三家走同一条路，不开新端口，沙箱里没有服务的凭据。

## 结构

| 路径 | 职责 |
|---|---|
| `src/agent/graph.py`、`api.py`、`auth.py` | 图、文件接口、鉴权 |
| `src/agent/config/` | 环境变量（`env.py`）和 assistant 的 context 格式（`context.py`） |
| `src/agent/adapters/` | 每个 harness 一个适配器：镜像、环境变量、启动命令、会话设置、补全生成的配置、插件命令 |
| `src/agent/files/` | assistant 的配置源：校验后替换，用 rulesync 生成各家配置，内置的 `rulesync` MCP 服务器 |
| `src/agent/sandbox/` | 沙箱的获取和续期、凭据、到 bridge 的连接、工作区 |
| `src/agent/session/` | ACP 客户端：会话、消息转换、人工介入、应答 MCP 请求、客户端工具 |
| `bridge/` | 沙箱里的 bridge 和沙箱镜像 |

## 本机运行

数据在 PostgreSQL 的 `codex` schema 里（`CREATE SCHEMA codex;`），表由 Zorvex 启动时创建。Docker 跑 OpenSandbox server 和沙箱
镜像；Python 依赖由 `uv` 装，rulesync 由 `npm ci` 装进项目的 `node_modules`：

```bash
cp .env.example .env    # 按下表填好
docker compose up -d --build --wait
uv sync
npm ci
uv run zorvex dev --port 2027 --no-db-check
```

服务器部署见 [DEPLOY.md](DEPLOY.md)。

| 环境变量 | 默认 | 说明 |
|---|---|---|
| `DATABASE_URI`、`REDIS_URI` | 必填 | Zorvex 的 PostgreSQL 和 Redis |
| `API_KEY` | 必填 | 调用 API 的密钥，至少 32 位，放在请求头 `x-api-key` |
| `OPEN_SANDBOX_API_KEY` | 必填 | OpenSandbox server 的 key，也用来签发 bridge 的 token |
| `SANDBOX_MOUNT_PATH` | 必填 | 共享磁盘的根，存 assistant 的配置；服务跑在容器里时要写宿主机上的 Linux 绝对路径 |
| `OPEN_SANDBOX_DOMAIN` | `localhost:8080` | OpenSandbox server 的地址 |
| `BUILD_PROXY` | 空 | 构建镜像用的 HTTP 代理 |
| `COMPOSE_PROFILES` | 空 | 设成 `server` 时，`docker compose up` 把本服务也作为容器启动 |

## Assistant

context 是服务配置和所有密钥，按 `src/agent/config/context.py` 校验，多出的字段会被拒绝：

| 字段 | 说明 |
|---|---|
| `gateway` | `url`、`key`、`protocol`。`url` 按 OpenAI 的写法到 `/v1`，走 Anthropic 格式时自动去掉 `/v1`，所以同时支持两种格式的网关（如 LiteLLM）三家可以共用一份。codex 只用 `openai`（Responses API），claude 只用 `anthropic`（Messages API），deepagents 都行，默认 `openai`。端口只能是 443 或 80；网关在本机时主机写 `host.docker.internal` |
| `model` | `name`、`effort`。写进各家的用户级配置，会话和沙箱里新起的 `codex`、`claude`、`dcode` 进程（脚本、插件、定时任务）都用它。codex 不设 `name` 时从网关的 `GET /models` 选；claude 设了 `name` 时 opus、sonnet、haiku 三档和子 agent 都用它；deepagents 必须设 `name`，不支持 `effort` |
| `permission` | `auto`（默认）、`edit`、`ask`、`plan`，见下表 |
| `sandbox` | `image` 镜像档位，`low`、`medium`（默认）或 `high`，见「沙箱」；`cpu`、`memory`，默认 `2`、`4Gi`；`egress` 出网白名单，空表示不限；`ttl` 最后一次运行后保留多久，默认 30 分钟，写 ISO 8601 时长（如 `PT2H`）或秒数，至少 1 分钟，`null` 为常驻；`env` 普通环境变量；`secrets`、`git` 见「凭据」 |
| `tools` | 客户端工具 `{"name", "description", "parameters"}`，由人答复结果 |
| `output` | 最终回答的 JSON Schema，作为指令附在用户消息后，服务不校验 |
| `extensions` | 按图名分开的原生配置，最后合并进 codex 的 `~/.codex/config.toml`、claude 的 `~/.claude/settings.json`、deepagents 的 `~/.deepagents/config.toml` |

| `permission` | codex | claude | deepagents |
|---|---|---|---|
| `auto` | `agent-full-access` | `bypassPermissions` | `--yolo` |
| `edit` | `agent`（判断有风险时才询问） | `acceptEdits` | 逐项询问 |
| `ask` | `read-only` | `default` | 逐项询问 |
| `plan` | `read-only` 加协作模式 `plan` | `plan` | 不支持 |

- codex 自带的沙箱（bubblewrap）在 OpenSandbox 里起不来，`edit`、`ask`、`plan` 下命令会先失败，再由模型决定是否申请到沙箱外
  执行，这时才询问。
- 运行时带的 `context` 只能覆盖 `model`、`permission`、`output`；带 `gateway`、`sandbox`、`extensions` 的运行和 cron 返回 403。
- 改配置用 `PATCH /assistants/<assistant_id>`，`context` 整个替换。三个系统 assistant（`assistant_id` 写图名）由服务启动时创建，
  不能用 API 改，用 [DEPLOY.md](DEPLOY.md) 里的 SQL 配置。

```bash
curl -s http://127.0.0.1:2027/assistants -H 'x-api-key: <API_KEY>' -H 'Content-Type: application/json' -d '{
  "graph_id": "claude",
  "context": {
    "gateway": {"url": "https://gateway.example.com/v1", "key": "sk-...", "protocol": "anthropic"},
    "model": {"name": "claude-sonnet-4-5"},
    "permission": "ask"
  }
}'
```

## 沙箱

- **创建**：沙箱在 assistant 第一次对话（运行）时才创建；建 assistant、改 context、上传配置都不会创建。
- **镜像**：每个 harness 三档，由 `sandbox.image` 选。`docker compose up --build` 用 `bridge/Dockerfile` 构建，这几个服务的
  `scale` 是 0，只出镜像、不起容器；标签是 `<agent 版本>-<档位>`，如 `opensandbox-codex:2.12.1-medium`，版本和适配器的 `VERSION`
  一致。

  | 档位 | 内容 |
  |---|---|
  | `low` | 简单环境：Python 3.12、Node.js 26、corepack、uv、git、curl、socat，以及该 harness 的 `codex`、`claude` 或 `dcode` 命令行 |
  | `medium`（默认） | `low` 加 `crontab`，见「定时任务」 |
  | `high` | `medium` 加 Google Chrome 稳定版、浏览器依赖和 `certutil`，能用 Playwright，约大 1.4 GB |

  - `high`：OpenSandbox 启动时用 `certutil` 把出网代理的 CA 装进 `~/.pki/nssdb`，Chrome 才信任 HTTPS；镜像里的 `node` 默认带
    `PLAYWRIGHT_MCP_HEADLESS=true`、`PLAYWRIGHT_MCP_SANDBOX=false`，插件或 `mcp.jsonc` 里的 Playwright MCP 无头、以 root 运行。
    codex 和 deepagents 启动 MCP 时会清掉环境变量，所以这两项放在 `node` 的包装里。Google Chrome 只有 amd64 版。
  - 镜像先装 harness 再按档往上叠，三档共用 harness 层；bridge 在最后一层，改了重建很快。
- **资源**：默认 2 核、4 GiB。实测一个线程一轮简单对话的内存峰值：codex 约 220 MiB，claude 约 350 MiB，deepagents 约 290 MiB，
  其中 bridge 和 OpenSandbox 的 execd 共约 75 MiB；`high` 档用 Playwright MCP 打开网页后，峰值 0.7 到 0.9 GiB。每多一个同时在用
  的线程多一个 agent 进程；MCP 服务器、插件安装和 agent 跑的构建、测试另算，所以不建议低于 1 GiB。
- **网络**：默认不限出网。`sandbox.egress` 列了主机时，只放行这些主机以及网关、`secrets` 的 `hosts` 和 `git` 的主机。
- **存活**：最后一次运行后保留 `sandbox.ttl`，运行中自动续期，到期停止，下次运行再建；`null` 时常驻，不用了要在 OpenSandbox 里
  手动删。改 `ttl` 的时长不换沙箱。
- **替换**：`graph_id`、`gateway`、`sandbox`（`ttl` 的时长除外，常驻与否算）、`SANDBOX_MOUNT_PATH`、镜像或 bridge 协议变了，
  下次运行换新沙箱。服务和 bridge 之间的约定一改，就把 `src/agent/sandbox/bridge.py` 的 `PROTOCOL` 加一。工作区随沙箱删除。
- **会话**：各家存会话的目录挂在共享磁盘上（见下面的目录结构），沙箱停了或换了，线程照样接着原会话；只把这些目录挂出来，HOME
  的其余部分（生成的配置、插件、缓存）仍随沙箱。镜像构建时写进 HOME 的文件（如 deepagents 的 yolo 确认）被挂载盖住时，bridge
  启动时从镜像里的副本补上。分叉、复制线程或会话续不上时才开新会话，第一轮带上之前的对话：从最近的往前取，每条最多 4000 字符，
  合计不超过 10 万字符，更早的省略并注明条数。
- **agent 进程**：每个线程一个，两次运行之间保留，闲置 15 分钟且没有等待答复的请求时回收；命令行、配置版本或服务提供的 MCP
  服务器变了，下次运行重启，会话接着用。没能启动或中途退出时，运行以 `Unavailable` 错误结束，消息说明是哪一种并提示重试，完整
  原因记在服务日志里（`The agent of thread <线程> stopped: ...`）。
- **定时任务**：`medium`、`high` 档有 `crontab`，由 busybox 的 crond 执行，bridge 启动时拉起它。任务继承沙箱的环境变量（密钥
  同样是占位符），HOME 是 `/data/home`；每次执行记在沙箱日志里，输出不会发出去，要自己重定向到文件。任务只在沙箱活着时跑：闲置
  超过 `ttl` 沙箱就停，被替换时任务表也会丢，要长期跑就把 `ttl` 设成 `null`。要按计划让 agent 干活，用服务的定时运行（`POST
  /threads/{thread_id}/runs/crons`），沙箱停了也会重建。

### 凭据

密钥不进沙箱：沙箱里是占位符，OpenSandbox 的 Credential Vault 在发出的请求头里换成真值。凭据随 context 明文存在数据库里，要控制
好数据库的访问和备份。

| 配置 | 作用 |
|---|---|
| `gateway.key` | 发往网关的请求头里换成真值 |
| `sandbox.secrets` | `{"<变量名>": {"value", "hosts"}}`：沙箱里同名环境变量是占位符，发往 `hosts` 的请求头里换成真值 |
| `sandbox.git` | `{"<主机>": {"token", "username"}}`：发往该主机的请求带 `Authorization: Basic`；`username` 默认 `x-access-token`，GitLab 用 `oauth2` |

- 只换请求头，只换 80、443 端口；`secrets` 的主机只认 HTTPS，网关是 `http://` 时也认 HTTP。git 只能走 HTTPS。
- 出网代理要解开 HTTPS 才能换值，程序要信任它的 CA。OpenSandbox 把 CA 装进了系统证书库，并设了 `NODE_EXTRA_CA_CERTS`、
  `SSL_CERT_FILE`、`REQUESTS_CA_BUNDLE`；镜像里的 `node` 总带 `--use-system-ca`，uv 用 `native-tls`，不靠这些变量。

## Agent 配置

指令、MCP、skill、子 agent、命令、hooks 和权限用 [rulesync](https://github.com/dyoshikawa/rulesync) 的源格式（版本锁定在
`package.json`），三家共用一份；插件只登记，由各家自己装。配置经文件接口上传，或在对话里让 agent 改，存在共享磁盘上：

```
<SANDBOX_MOUNT_PATH>/assistants/<assistant_id>/
├─ files/         源：rules/、subagents/、commands/ 下的 Markdown，skills/<skill>/（根下要有 SKILL.md），
│                 mcp.jsonc、hooks.jsonc、permissions.jsonc，登记插件的 plugins.json
├─ codex/         生成的配置，每个版本一个目录，最后一次用到后保留 1 小时
├─ claude/
├─ deepagents/
└─ sessions/      各家的会话目录，挂进沙箱的 HOME：codex 的 .codex/sessions、.codex/archived_sessions，claude 的
                  .claude/projects，deepagents 的 .deepagents/.state、.deepagents/conversation_history
```

- 每次运行前按 `files/`、context 和生成代码算版本，没变就跳过；变了就用 rulesync 为当前 harness 生成一份 HOME 结构的配置，再由
  适配器补全。沙箱把它只读挂到 `/etc/agent/home`；每次运行把自己算出的版本交给 bridge，bridge 把这个版本复制进 HOME（逐个文件
  原子替换），改动在每个线程的下一次运行生效。备份 `files/`、`sessions/` 和数据库；`sessions/` 只在会话续得上时有用，丢了
  线程会改为带上之前的对话开新会话。删线程不会删它的会话文件。
- 运行中改配置不影响这次运行的启动：版本在运行开始时就定了，生成时读源目录和替换源目录互斥。同一沙箱的线程共用一个 HOME，后
  启动的运行会把 HOME 换成它的版本，所以还在跑的运行之后再读的文件（比如 skill 的附件）可能已是新版本。
- 改动都在副本上做，用 rulesync 为三家各生成一次做校验，通过才替换，不通过返回 400 和原因。同一个 assistant 的改动排队执行，
  不会互相覆盖。
- `mcp.jsonc` 里的密钥只写 `${变量名}`，也可以写 `${变量名:-默认值}` 或拼在其他文字里；变量要在 `sandbox.secrets` 或
  `sandbox.env` 里定义，所以先改 context，再上传引用它们的文件。

| 方法 | 路径 | 作用 |
|---|---|---|
| `POST` | `/assistants/{assistant_id}/files` | 上传，`files` 可多个，`.zip`、`.tar`、`.tar.gz`、`.tgz` 会解压；`path` 是目标目录 |
| `GET` | `/assistants/{assistant_id}/files` | 列出，`path` 限定目录 |
| `GET` | `/assistants/{assistant_id}/files/{path}` | 下载 |
| `DELETE` | `/assistants/{assistant_id}/files/{path}` | 删除文件或目录 |

```bash
curl -s http://127.0.0.1:2027/assistants/<assistant_id>/files -H 'x-api-key: <API_KEY>' -F path=rules -F files=@overview.md
```

### 三家的差异

rulesync 用 `--global` 为当前 harness 生成用户级配置，对该 assistant 的所有线程生效。源文件默认三家都可用：frontmatter 不写
`targets` 就是全部 harness，只有写了某家才限定；配置跟着 assistant 走，换 `graph_id` 后按新 harness 重新生成。下表是本仓库锁定
的 rulesync 43.18.1 的实测结果，路径都在 HOME 下：

| 源 | claude | codex | deepagents |
|---|---|---|---|
| 规则 | 根规则写进 `.claude/CLAUDE.md`，其余进 `.claude/rules/`，按 `globs` 生效 | 全部合并写进 `.codex/AGENTS.md` | 全部合并写进 `.deepagents/agent/AGENTS.md`，作为记忆放进系统提示 |
| `mcp.jsonc` | `.claude.json` | `.codex/config.toml` | `.deepagents/.mcp.json` |
| skill | `.claude/skills/` | `.agents/skills/` | `.deepagents/agent/skills/` |
| 子 agent | `.claude/agents/*.md` | `.codex/agents/*.toml`，codex 默认开着 `multi_agent` | `.deepagents/agent/agents/<名字>/AGENTS.md` |
| 命令 | `.claude/commands/` | `.codex/prompts/` | 不支持，跳过 |
| `hooks.jsonc` | `.claude/settings.json` | `.codex/hooks.json`，不支持 `notification`，跳过 | `.deepagents/hooks.json` |
| `permissions.jsonc` | `.claude/settings.json` 的 allow、ask、deny | 只收 `bash` 的前缀规则（`.codex/rules/rulesync.rules`），路径规则丢弃；`codexcli` 段写进 `config.toml` | 不生成 |

- 三家都用不了的只有表里写着「不支持」「不生成」的部分：deepagents 没有命令和权限文件，codex 没有 `notification` hook。
- `permission` 决定整体模式，`permissions.jsonc` 在它之下细化。`hooks.jsonc` 的命令在线程的工作区里执行，用内联命令或绝对路径。

rulesync 之后，适配器补上它覆盖不到的部分：

| | claude | codex | deepagents |
|---|---|---|---|
| 网关和模型 | 环境变量 `ANTHROPIC_BASE_URL`、`ANTHROPIC_AUTH_TOKEN`；`settings.json` 的 `env` 里把模型名填进各档模型的变量 | `config.toml` 里的 provider `gateway`，以及 `model`、`model_reasoning_effort` | 环境变量 `OPENAI_*` 或 `ANTHROPIC_*`；`config.toml` 的 `[models] default = "<协议>:<模型>"` |
| MCP 启动超时 2 分钟 | `MCP_TIMEOUT` | `startup_timeout_sec`；并设 `mcp_optional_startup_grace_ms = 0`，否则每轮只等 1 秒，没起来的服务器这一轮看不到 | 不限时 |
| MCP 调用超时 10 分钟 | `MCP_TOOL_TIMEOUT` | `tool_timeout_sec` | `DEEPAGENTS_CODE_MCP_TOOL_TIMEOUT` |
| `mcp.jsonc` 里的 `${变量}` | 原样支持 | 不展开，用 `sh` 包一层 | 原样支持；启动 MCP 时会清掉环境变量，补上 `SSL_CERT_FILE`、`REQUESTS_CA_BUNDLE` |

npx、uvx 启动的服务器在新沙箱第一次要下载，约 1 分钟，所以启动超时放宽到 2 分钟。

### 在对话里改配置

用户让 agent 装插件、skill、加规则、配 MCP 时，不论哪个 harness 都走同一个工具：

- 三家的配置里都有内置的 MCP 服务器 `rulesync`，即 rulesync 自带的 MCP 服务器。它只有一个工具 `rulesyncTool`：按 feature（`rule`、
  `skill`、`subagent`、`command`、`mcp`、`hooks`、`permissions`）做 `list`、`get`、`put`、`delete`；另有登记插件的 `plugin`、
  从 Git 仓库拿 skill、命令、子 agent 的 `add`（`transport` 为 `git`，不受 GitHub API 的次数限制），以及 `fetch` 和查文档的
  `docs`。`generate`、`init`、`import` 不开放，生成由平台为每家做。
- 一条内置规则要求 agent 只用这个工具改配置，不用各家自带的安装命令、skill 安装器，也不手写 HOME 下的配置文件；并告诉用户改动
  装进了 harness 的用户级配置，而不是指向工具返回的 `.rulesync/...` 路径。规则和服务器定义在 `src/agent/files/overlay/`，生成时作为
  rulesync 的后一个源目录叠加，不出现在 `files/` 里。
- 工具在服务里执行，和文件接口一样在副本上改、校验、替换；不通过时什么都不改，把原因返回给 agent。改动从下一条消息起生效。
  调用超时 10 分钟；`edit`、`ask` 下调用它和其他工具一样要批准。
- 私有仓库用 `sandbox.git` 的凭据：git 克隆按主机带上 token，`fetch` 走 GitHub API 时用 `github.com` 的 token。

### 插件

Claude Code 或 Codex 格式的插件不经 rulesync 转换，登记后由各家自己装，插件自带的脚本和 hooks 照常可用。

- 登记在 `files/plugins.json`，对话里用 `plugin`：`{"marketplaces": {"<市场名>": "https://<...>.git"}, "plugins":
  ["<插件>@<市场名>"]}`。市场名是市场仓库里 `.claude-plugin/marketplace.json` 的 `name`；地址要用 HTTPS 并以 `.git` 结尾；插件的
  市场必须已登记。
- 适配器把登记转成各家的命令：`claude plugin`、`codex plugin`、`dcode plugin` 的 `marketplace add`、安装和卸载（codex 是 `add`、
  `remove`，另两家是 `install`、`uninstall`）。bridge 每换一个配置版本，先卸载登记里去掉的插件，再复制新配置，再加市场、安装。这些
  命令都能重复执行；每条失败重试 3 次、每次最多 10 分钟，输出以 `[setup]` 开头记在沙箱日志里。codex 只认 `config.toml` 里登记过
  的市场，复制新配置会冲掉它，所以适配器把市场直接写进 `config.toml`。
- 装完才拉起 agent，登记后的下一条消息要等安装。claude 和 dcode 浅克隆市场；codex 克隆完整历史，更受网络影响，官方市场在本机
  测试里从 6 秒到 2.5 分钟不等。沙箱重建后重装。

### 编写插件

各家能用插件里的哪些部分（skills、MCP 服务器、agents 是实测，commands、hooks 依据各家源码）：

| 插件里的 | claude | codex | deepagents |
|---|---|---|---|
| skills | ✓ | ✓ | ✓ |
| MCP 服务器（`.mcp.json`） | ✓ | ✓ | ✓ |
| agents | ✓ | ✗ | ✗ |
| commands | ✓ | 转成 skill，要有 `description`，不超过 4 KB | ✗ |
| hooks | ✓ | ✓ | ✓ |

- 用 Claude Code 的插件和市场格式（`.claude-plugin/plugin.json`、`.claude-plugin/marketplace.json`），三家都认。
- 三家都要用的子 agent 和命令不要只放在插件里：放进源文件的 `subagents/`、`commands/`，或用 `add` 从插件仓库导入，由 rulesync
  转给各家（deepagents 没有命令）。
- 要用密钥的 MCP 服务器写进 `mcp.jsonc`，不要放在插件里。插件的 `.mcp.json` 里写 `${变量}` 时，codex 不展开，只透传它自己的
  `env_vars` 列出的变量；deepagents 只传 `env` 里写明的变量；平台只能替 `mcp.jsonc` 抹平这些差异。密钥要放在请求头里，
  Credential Vault 不换 URL 和请求体里的值。
- MCP 服务器要启动快：codex 给插件里的服务器默认 30 秒，超时的下一轮重连；claude 2 分钟；deepagents 不限。npx、uvx 首次启动要
  下载依赖。
- 出网经代理解开 HTTPS，服务器要信任系统证书库：Node 已处理；Python 不要只靠 certifi（可用 `truststore`），deepagents 启动插件里
  的服务器时会清掉 `SSL_CERT_FILE` 等变量。
- 设了 `sandbox.egress` 时，市场仓库的主机和 npm、PyPI 等下载源都要列进去。
- 市场仓库要小，codex 克隆完整历史。
- 要用浏览器的插件（如 playwright）把 `sandbox.image` 设成 `high`。沙箱里不能做交互式登录（如 OAuth 回调）。

## 输入与输出

用户消息是文字或 LangChain 内容块（文字、图片）。线程里写回的消息格式和 harness 无关：

| 消息 | 格式 |
|---|---|
| 回复 | `AIMessage`，文字内容；最后一条带 `usage_metadata` |
| 推理 | `AIMessage`，内容是 `[{"type": "reasoning", "reasoning": "..."}]` |
| 工具调用 | `AIMessage.tool_calls`，`name` 是 ACP 的工具类别（`execute`、`read`、`edit`、`delete`、`move`、`search`、`fetch`、`think`），`args` 按类别统一：`execute` 是 `{"command"}`，文件类是 `{"path"}`，`fetch` 是 `{"url"}`，`search` 是 `{"query"}`。MCP 工具和类别之外的工具用 agent 给的工具名（写法各家不同，如 codex 的 `mcp.rulesync.rulesyncTool`、deepagents 的 `rulesync_rulesyncTool`），`args` 是调用参数 |
| 工具结果 | `ToolMessage`，`status` 为 `success` 或 `error`；内容是命令输出、文件修改的统一 diff 或 agent 返回的文字 |

`stream_mode` 加 `custom` 能收到 agent 原始的 ACP 更新 `{"sessionId", "update"}`。

- **复制线程**：第一次运行拷贝源线程的工作区并分叉会话；deepagents 不能分叉，新建会话并带上之前的对话。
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
- `output` 和规则只是指令，模型可能不遵守。
- deepagents 把规则、记忆和 skill 列表都放在系统提示里，网关的路由要原样转发系统提示。本机测试的网关上，`codex/gpt-5.6-luna`
  会丢掉它，模型只看得到工具；换成 `azure/gpt-5.6-luna` 就正常。codex 不受影响。
- claude 要求网关支持 Anthropic Messages 格式（`/v1/messages`）；只有 OpenAI 格式的网关时，在前面放一个能转换格式的网关（如
  LiteLLM）。
- 网关把 Claude Code 请求里的 `metadata.user_id` 转成 OpenAI 的 `user` 参数，上游不支持时报 `Unsupported parameter: user`，要在
  网关上丢掉它（LiteLLM 的 `drop_params` 或模型上的 `additional_drop_params: ["user"]`）。
- codex 用它模型表里没有的模型时，每轮开头多一条 `Model metadata ... not found` 提示。
- 工具结果的文字由 agent 生成：codex 给原始输出，deepagents 和 claude 会加 Markdown。
