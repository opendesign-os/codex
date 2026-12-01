# 部署 codex

在 Linux 服务器上用 Docker 部署，可以直接用 Docker Compose，也可以用 Dokploy。环境变量和 assistant 配置的含义见
[README.md](README.md)。

服务器和本机共用同一个 `docker-compose.yml`。`COMPOSE_PROFILES=server` 时它启动三样东西：

- **codex**：本服务，镜像由 `Dockerfile` 构建，用 host 网络监听 2027 端口；
- **opensandbox-server**：OpenSandbox server，监听 `127.0.0.1:8080`，在本机 Docker 上为每个 assistant 创建沙箱；
- **opensandbox-codex**：沙箱镜像，装着 `uv.lock` 锁定版本的 Codex，构建完就退出。

PostgreSQL 和 Redis 用已有的。codex 用 host 网络，`.env` 里的数据库地址（包括 `localhost`）在容器里照样可用。

## 准备服务器

- Linux，Docker Engine 25 或更新版本，Compose 插件 2.23.1 或更新版本。
- 已有的 PostgreSQL，以及 Redis 5.0 或更新版本。
- 网络：构建时要能访问 Docker Hub、ghcr.io、Debian 和 PyPI；运行时要能访问模型网关。

只做一次：

```bash
# 连 PostgreSQL 的命令，二选一：本机有 psql 用第一行，PostgreSQL 在容器里用第二行
PSQL='psql postgresql://<用户>:<密码>@127.0.0.1:5432/<库>'
PSQL='docker exec -i <PostgreSQL 容器名> psql -U <用户> -d <库>'

$PSQL -c 'CREATE SCHEMA codex;'
sudo mkdir -p /srv/codex/.agent
openssl rand -hex 32   # API_KEY
openssl rand -hex 32   # OPEN_SANDBOX_API_KEY

# Docker 把沙箱端口 40000–49151 发布在所有网卡上，它的 NAT 规则绕过 INPUT 链，ufw 也拦不住。
# eth0 换成公网网卡并持久化规则；也可以用云安全组，只放行 SSH 和对外的 HTTPS
sudo iptables -I DOCKER-USER -i eth0 -p tcp -m conntrack --ctorigdstport 40000:49151 --ctdir ORIGINAL -j DROP
```

服务器上的环境变量：

```dotenv
DATABASE_URI=postgresql://<用户>:<密码>@127.0.0.1:5432/<库>?options=-csearch_path%3Dcodex
REDIS_URI=redis://127.0.0.1:6379/3
API_KEY=<第一个密钥>
OPEN_SANDBOX_API_KEY=<第二个密钥>
SANDBOX_MOUNT_PATH=/srv/codex
COMPOSE_PROFILES=server
BUILD_PROXY=
```

`COMPOSE_PROFILES=server` 必填，否则不启动 codex；不要设 `CODEX_VERSION`。服务器能直接访问外网时 `BUILD_PROXY` 留空。值里有
`$` 的用单引号括起来。数据库密码里有 `@`、`:`、`/`、`#`、`?`、`%` 等字符时，写进 `DATABASE_URI` 前要做百分号编码（如 `@` 写成
`%40`），在服务器上用这条命令生成，输入不回显：

```bash
python3 -c "import getpass, urllib.parse; print(urllib.parse.quote(getpass.getpass('密码: '), safe=''))"
```

## 用 Docker Compose 部署

```bash
git clone https://github.com/opendesign-os/codex.git
cd codex
cp .env.example .env
chmod 600 .env
vi .env
docker compose up -d --build
```

构建镜像后先启动 OpenSandbox server，等它健康再启动 codex。codex 每次启动执行新的数据库迁移，首次启动创建系统 assistant
`codex`。以后更新用 `git pull && docker compose up -d --build`。

## 用 Dokploy 部署

Dokploy 部署的是 GitHub 上 `https://github.com/opendesign-os/codex.git` 的 `main` 分支，没推送的改动不会部署。

1. **连接 GitHub**：Settings → Git → GitHub → Create GitHub App，装到 `opendesign-os` 组织，授权 `codex` 仓库。不用 GitHub
   App 的话跳过这一步，第 3 步改用 Git 地址。
2. **关掉会误删沙箱的设置**：服务器设置里关掉 Daily Docker Cleanup，它会删掉本机构建的沙箱镜像；不要点 Clean unused volumes，
   它会删掉沙箱的卷；Traefik dashboard 保持关闭，它占用的 8080 是 OpenSandbox 要用的。
3. **创建 Compose 服务**：项目 → Create Service → Compose。Compose Type 选 Docker Compose（不是 Stack），Provider 选 GitHub
   和 `opendesign-os/codex`，Branch 填 `main`，Compose Path 填 `./docker-compose.yml`。跳过了第 1 步的话 Provider 选 Git，
   填仓库地址；仓库是私有的就用 `git@github.com:opendesign-os/codex.git`，并在 Dokploy 里配 SSH Key。不要在 Domains 标签页
   加域名，也不要开 Isolated Deployment：codex 用 host 网络，这两项会让部署失败。
4. **环境变量**：Environment 标签页按上面填。PostgreSQL 或 Redis 建在 Dokploy 里时，给它开 External Port，地址写
   `127.0.0.1:<External Port>`。
5. **部署**：点 Deploy，日志在 Deployments 标签页，第一次要构建两个镜像。以后推送到 `main` 再点 Deploy；也可以打开
   Autodeploy，推送后自动部署，用 Git 地址时要把 Deployments 标签页的 Webhook URL 加到 GitHub 仓库的 Webhooks。

绑定域名和 HTTPS 不用 Domains 标签页，而是给 Dokploy 的 Traefik 写文件配置。先把域名的 A 记录指向服务器：

```bash
# 开着 ufw 时，放行 Docker 网段访问 2027
sudo ufw allow from 172.16.0.0/12 to any port 2027 proto tcp

# 确认 Traefik 能访问宿主机的 2027；不通就把 172.17.0.1 换成 hostname -I 里的内网 IP，下面的配置一起换
docker exec dokploy-traefik wget -qO- http://172.17.0.1:2027/ok

sudo tee /etc/dokploy/traefik/dynamic/codex-api.yml >/dev/null <<'EOF'
http:
  routers:
    codex-api-http:
      rule: "Host(`codex.example.com`)"
      entryPoints: [web]
      middlewares: [redirect-to-https@file]
      service: codex-api
    codex-api:
      rule: "Host(`codex.example.com`)"
      entryPoints: [websecure]
      service: codex-api
      tls:
        certResolver: letsencrypt
  services:
    codex-api:
      loadBalancer:
        servers:
          - url: "http://172.17.0.1:2027"
EOF

curl -s https://codex.example.com/ok
```

配置保存即生效。最后在云安全组里关掉 2027 的公网访问，只放行 22、80、443 和 Dokploy 面板的端口。

## 配置系统 assistant

用 README「创建与修改」里的 SQL 给系统 assistant 写入 `gateway` 等字段（`gateway.url` 要是服务器能访问的地址），用 `$PSQL`
执行；再按它的 id 建 assistant 目录：

```bash
ID=$($PSQL -tAc "SELECT assistant_id FROM codex.assistant WHERE graph_id = 'codex' AND user_id = 'system'")
sudo mkdir -p /srv/codex/.agent/$ID
```

每个 assistant 的 skills、MCP（`config.toml`）、插件和 `AGENTS.md` 放在 `/srv/codex/.agent/<assistant_id>/` 下，结构见
README「assistant 目录」。这些文件由别的程序写到其他目录时，把 `SANDBOX_MOUNT_PATH` 填成那个目录，结构不变。

## 验证

```bash
docker ps -a   # opensandbox-server 和 codex 是 healthy，opensandbox-codex 是 Exited (0)
curl -s http://127.0.0.1:2027/ok
curl -s http://127.0.0.1:2027/runs/wait -H 'x-api-key: <API_KEY>' -H 'Content-Type: application/json' \
  -d '{"assistant_id": "codex", "input": {"messages": [{"role": "user", "content": "Reply with only OK."}]}}'
```

第一次运行要创建沙箱，耗时较长；返回的最后一条消息是 `OK` 就成功了。

## 安全

- **API**：除 `/ok` 和 `/info` 外，请求都要带正确的 `x-api-key`。2027 端口不要直接对公网开放，在前面加 HTTPS 反向代理。
- **密钥**：`.env` 的权限设为 600。assistant 的 context 连同网关 key 以明文存在数据库里，数据库的访问权限和备份要严格控制。
- **assistant 目录**：整个挂进沙箱，`config.toml` 里的 MCP token 对 Codex 可见。能写这个目录就能改这个 assistant 的 Codex 设置，
  写权限要控制。

## 运维

| 事项 | 命令 |
|---|---|
| 日志 | `docker compose logs -f codex`、`docker compose logs -f opensandbox-server`，单个沙箱用 `docker logs <container>` |
| 重启 | `docker compose restart codex` |
| 备份 | `pg_dump --schema=codex`，每个 assistant 的卷 `agentos-codex-<assistant_id>`，以及 `/srv/codex/.agent` |

- 重启或重新部署 codex 时，进行中的运行有 30 秒收尾，没完成的放回队列，重启后重新开始；等待答复的请求保存在沙箱里，不受影响。
- `uv.lock` 里的 `openai-codex-cli-bin` 升级后，`docker-compose.yml` 里 `CODEX_VERSION` 的默认值要跟着改。旧镜像的沙箱会在下次
  运行时被替换，卷里的工作区和会话保留，其中等待答复的请求丢失。

## 从 skills 目录升级

旧版只挂载 `<SANDBOX_MOUNT_PATH>/.agent/skills/<assistant_id>`，MCP、指令和 Codex 的其他设置写在 assistant 的 context 里
（`mcp`、`instructions`、`extensions.codex.config`）。新版都改放 assistant 目录，context 里还带着这些字段的 assistant 运行会失败。
部署新版前：

1. 把 skills 挪进各自的 assistant 目录：

   ```bash
   cd /srv/codex/.agent
   for d in skills/*/; do id=$(basename "$d"); sudo mkdir -p "$id" && sudo mv "$d" "$id/skills"; done
   sudo rmdir skills
   ```

2. 找出 context 里还有旧字段的 assistant：

   ```bash
   $PSQL -c "SELECT assistant_id, name FROM codex.assistant
             WHERE context ?| array['mcp', 'instructions'] OR context #> '{extensions,codex}' ? 'config'"
   ```

   `mcp` 的每一项写成 `config.toml` 的 `[mcp_servers.<name>]`（`headers` 改叫 `http_headers`），`instructions` 写进
   `AGENTS.md`，`extensions.codex.config` 的键写进 `config.toml`；再用 `PATCH /assistants/<assistant_id>` 去掉这些字段，系统
   assistant 用 README「创建与修改」里的 SQL。

部署后每个 assistant 的沙箱在下一次运行时换成新的：正在进行的运行被打断，等待答复的请求丢失，卷里的工作区和会话保留。

## 排障

| 现象 | 处理 |
|---|---|
| `required variable OPEN_SANDBOX_API_KEY is missing a value` | 在 `.env` 所在的仓库根目录运行 `docker compose`。 |
| `docker compose up` 没有启动 codex | 设 `COMPOSE_PROFILES=server`。 |
| 启动日志里有 `no schema has been selected to create in` | 数据库里还没建 `codex` schema。 |
| 启动日志里有 `API_KEY` 的校验错误 | `API_KEY` 至少 32 位。 |
| 请求返回 401 `Missing or invalid x-api-key header` | 请求头带上 `x-api-key: <API_KEY>`。 |
| 连不上数据库或 Redis | `DATABASE_URI` 和 `REDIS_URI` 要写宿主机能访问的地址。 |
| 启动日志里有 `failed to resolve host '<一段字符>@<主机>'` | 数据库密码里的 `@` 等字符没有编码，按「准备服务器」里的方法编码后重新部署。 |
| 运行报 `SandboxApiException`，OpenSandbox 日志里有 `images/<id>/json` 404 | 同一标签的沙箱镜像重建过。`docker rm -f` 旧的 `sandbox-<id>` 和 `sandbox-egress-<id>` 容器，下次运行会重建。 |
| 沙箱启动时 `assistant` 挂载失败 | 先建好 `SANDBOX_MOUNT_PATH/.agent/<assistant_id>`。 |
| 运行报 `Syncing the assistant directory into Codex's home failed` | 按报错改 assistant 目录，多半是 `marketplace.json` 或 `plugin.json` 写错了、`path` 指向的插件不存在。 |
| 运行报 `mcp`、`instructions` 或 `config` 的 `Extra inputs are not permitted` | assistant 的 context 还带着旧字段，按「从 skills 目录升级」移走。 |
| 沙箱一直不就绪，egress sidecar 的就绪检查失败 | 检查 `docker-compose.yml` 里 opensandbox-server 的 `extra_hosts` 和 `host_ip`。 |
| 发往 `127.0.0.1` 的请求走了代理 | 设了 `HTTP_PROXY` 或 `HTTPS_PROXY` 时，加上 `NO_PROXY=127.0.0.1,localhost`。 |
| 运行因连接网关出错而中止 | 服务器要能访问 `gateway.url` 的主机；Codex 要访问的其他主机加进 `sandbox.egress`。 |
