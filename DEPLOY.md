# 部署 codex

在 Linux 服务器上用 Docker 部署，可以直接用 Docker Compose，也可以用 Dokploy。环境变量和 assistant 配置的含义见
[README.md](README.md)。

服务器和本机共用同一个 `docker-compose.yml`。`COMPOSE_PROFILES=server` 时它启动三样东西：

- **codex**：本服务，镜像由 `Dockerfile` 构建，用 host 网络监听 2027 端口，按原路径挂载 `SANDBOX_MOUNT_PATH`，上传的文件写在
  那里；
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
2. **关掉会误删沙箱的设置**：服务器设置里关掉 Daily Docker Cleanup，它会删掉本机构建的沙箱镜像；Traefik dashboard 保持关闭，
   它占用的 8080 是 OpenSandbox 要用的。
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

用 README「创建与修改」里的 SQL 给系统 assistant 写入 `gateway` 等字段（`gateway.url` 要是服务器能访问的地址）：

```bash
$PSQL <<'SQL'
-- 粘贴 README「创建与修改」里的 SQL
SQL
```

每个 assistant 的 skills、MCP、插件和 `AGENTS.md` 放在 `/srv/codex/.agent/<assistant_id>/` 下，结构见 README「Codex 配置」，
用 README「文件上传」里的接口放进去，系统 assistant 的 id 固定是 `f8f5e886-a5d1-5e80-8aab-644bfb974d07`。这些文件由别的程序直接
写到其他目录时，把 `SANDBOX_MOUNT_PATH` 填成那个目录，结构不变。

## 验证

```bash
docker ps -a   # opensandbox-server 和 codex 是 healthy，opensandbox-codex 是 Exited (0)
curl -s http://127.0.0.1:2027/ok
curl -s http://127.0.0.1:2027/runs/wait -H 'x-api-key: <API_KEY>' -H 'Content-Type: application/json' \
  -d '{"assistant_id": "codex", "input": {"messages": [{"role": "user", "content": "Reply with only OK."}]}}'
```

第一次运行要创建沙箱，耗时较长；返回的最后一条消息是 `OK` 就成功了。

## 安全

- **API**：2027 端口不要直接对公网开放，在前面加 HTTPS 反向代理。
- **密钥**：`.env` 的权限设为 600。assistant 的 context 连同网关 key、`sandbox.secrets` 和 `sandbox.git` 以明文存在数据库里；run 的
  context 只在 Zorvex 开启静态加密时加密。数据库的访问权限和备份要严格控制。
- **assistant 目录**：读写挂进沙箱，每个沙箱只挂自己那个 assistant 的目录。Codex 能改这个 assistant 的指令、MCP、插件和 skill，
  提示注入也可能借它改，改动影响之后所有会话；写在里面的 token 对 Codex 可见，token 要放进 `sandbox.secrets`。上传接口只认
  `API_KEY`，持有它就能改任何 assistant 的目录。
- **容器用户**：沙箱里的 Codex 以 root 写 assistant 目录，codex 容器也以 root 运行，这样上传能覆盖 Codex 写的文件。

## 运维

| 事项 | 命令 |
|---|---|
| 日志 | `docker compose logs -f codex`、`docker compose logs -f opensandbox-server`，单个沙箱用 `docker logs <container>` |
| 重启 | `docker compose restart codex` |
| 备份 | `pg_dump --schema=codex` 和 `/srv/codex/.agent`；工作区和会话随沙箱删除，不用备份 |

- 重启或重新部署 codex 时，进行中的运行有 30 秒收尾，没完成的放回队列，重启后重新开始；等待答复的请求保存在沙箱里，不受影响。
- `uv.lock` 里的 `openai-codex-cli-bin` 升级后，`docker-compose.yml` 里 `CODEX_VERSION` 的默认值要跟着改；各 assistant 的沙箱在
  下次运行时被替换，见 README「沙箱」。

## 排障

| 现象 | 处理 |
|---|---|
| `required variable ... is missing a value` | 在 `.env` 所在的仓库根目录运行 `docker compose`，并填好 `OPEN_SANDBOX_API_KEY` 和 `SANDBOX_MOUNT_PATH`。 |
| `docker compose up` 没有启动 codex | 设 `COMPOSE_PROFILES=server`。 |
| 启动日志里有 `no schema has been selected to create in` | 数据库里还没建 `codex` schema。 |
| 启动日志里有 `Env` 的 `ValidationError` | 按报错补齐 `.env`：`API_KEY` 至少 32 位，`OPEN_SANDBOX_API_KEY` 和 `SANDBOX_MOUNT_PATH` 必填。 |
| 请求返回 401 `Missing or invalid x-api-key header` | 请求头带上 `x-api-key: <API_KEY>`。 |
| 连不上数据库或 Redis | `DATABASE_URI` 和 `REDIS_URI` 要写宿主机能访问的地址。 |
| 启动日志里有 `failed to resolve host '<一段字符>@<主机>'` | 数据库密码里的 `@` 等字符没有编码，按「准备服务器」里的方法编码后重新部署。 |
| 运行报 `SandboxApiException`，OpenSandbox 日志里有 `images/<id>/json` 404 | 同一标签的沙箱镜像重建过。`docker rm -f` 旧的 `sandbox-<id>` 和 `sandbox-egress-<id>` 容器，下次运行会重建。 |
| Codex 读不到 AGENTS.md、skills 或 MCP | 文件要放在 `SANDBOX_MOUNT_PATH/.agent/<assistant_id>/` 下。目录不存在时 Docker 会挂一个空目录，不报错。 |
| 线程里有 `Skipped while syncing the assistant directory` | 按消息改 assistant 目录，多半是 `marketplace.json` 或 `plugin.json` 写错了、`path` 写成了绝对路径或指向的插件不存在。 |
| 沙箱一直不就绪，egress sidecar 的就绪检查失败 | 检查 `docker-compose.yml` 里 opensandbox-server 的 `extra_hosts` 和 `host_ip`。 |
| 发往 `127.0.0.1` 的请求走了代理 | 设了 `HTTP_PROXY` 或 `HTTPS_PROXY` 时，加上 `NO_PROXY=127.0.0.1,localhost`。 |
| 运行因连接网关出错而中止 | 服务器要能访问 `gateway.url` 的主机；Codex 要访问的其他主机加进 `sandbox.egress`。 |
| MCP server 起不来、返回 401，或收到的是 `injected-by-credential-vault-...` | 变量名要配在 `sandbox.secrets` 里，`hosts` 要包含 server 的主机，server 要是 443 端口的 HTTPS。 |
| git 要求输入用户名，或报 401、403、`Repository not found` | `sandbox.git` 里要有这个主机，`username` 要符合平台要求，token 要有这个仓库的权限；仓库地址要用 `https://`。 |
