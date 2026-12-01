# 部署 codex

在 Linux 服务器上用 Docker 部署：拉代码、填 `.env`、执行一条命令。环境变量和 assistant 配置的含义见 [README.md](README.md)。

服务器和本机共用同一个 `docker-compose.yml`。`.env` 里设 `COMPOSE_PROFILES=server` 时它启动三样东西：

- **codex**：本服务，镜像由 `Dockerfile` 构建，用 host 网络监听 2027 端口；
- **opensandbox-server**：OpenSandbox server，在本机 Docker 上为每个 assistant 创建沙箱；
- **opensandbox-codex**：沙箱镜像，装着 `uv.lock` 锁定版本的 Codex。

PostgreSQL 和 Redis 用服务器上已有的。codex 用 host 网络，所以 `.env` 里的数据库地址（包括 `localhost`）和 OpenSandbox 返回的
`127.0.0.1` 沙箱地址在容器里都能直接访问。

## 准备

- Linux，Docker Engine 25 或更新版本，Compose 插件 2.23.1 或更新版本。
- 已有的 PostgreSQL，以及 Redis 5.0 或更新版本；先建好 schema：`CREATE SCHEMA codex;`。
- 网络：构建时要能访问 Docker Hub、ghcr.io、Debian 和 PyPI；运行时要能访问模型网关。

## 部署

```bash
git clone https://github.com/opendesign-os/codex.git
cd codex
cp .env.example .env
chmod 600 .env
vi .env
docker compose up -d --build
docker compose ps
```

`.env` 在服务器上：`API_KEY` 和 `OPEN_SANDBOX_API_KEY` 各填一个 `openssl rand -hex 32` 的输出，`DATABASE_URI` 保留末尾的
`?options=-csearch_path%3Dcodex`，`SANDBOX_MOUNT_PATH=/srv/codex`，`COMPOSE_PROFILES=server`；服务器能直接访问外网时
`BUILD_PROXY` 留空。

`docker compose up -d --build` 构建镜像，启动 OpenSandbox server，等它健康后再启动 codex。codex 每次启动都会执行新的数据库迁移，
首次启动还会创建系统 assistant `codex`。

## skills 目录

每个 assistant 的 skills 放在 `/srv/codex/.agent/skills/<assistant_id>/` 下，一个 skill 一个子目录，里面是它的 `SKILL.md`。
沙箱把这个目录只读挂到 `/etc/codex/skills`；`docker-compose.yml` 会把 `SANDBOX_MOUNT_PATH` 加进 OpenSandbox 的
`allowed_host_paths`。skills 由别的程序写到其他目录时，把 `SANDBOX_MOUNT_PATH` 填成那个目录，结构不变。

```bash
sudo mkdir -p /srv/codex/.agent/skills
```

## 配置 assistant

按 README「Assistant 配置」给系统 assistant 写入 `gateway` 等字段，`gateway.url` 要填服务器能访问的地址。再按它的 id 建
skills 目录：

```bash
curl -s http://127.0.0.1:2027/assistants/search -H 'x-api-key: <API_KEY>' -H 'Content-Type: application/json' -d '{"graph_id": "codex"}'
sudo mkdir -p /srv/codex/.agent/skills/<assistant_id>
```

## 验证

```bash
curl -s http://127.0.0.1:2027/ok
curl -s http://127.0.0.1:2027/runs/wait -H 'x-api-key: <API_KEY>' -H 'Content-Type: application/json' \
  -d '{"assistant_id": "codex", "input": {"messages": [{"role": "user", "content": "Reply with only OK."}]}}'
```

第一次运行要创建沙箱，耗时较长；返回的最后一条消息应该是 `OK`。

## 安全

- **API**：除 `/ok` 和 `/info` 外，请求都要带正确的 `x-api-key`。2027 端口直接对外；走公网时在前面加一层 HTTPS 反向代理。
- **沙箱端口**：Docker 把沙箱端口（40000–49151）发布在所有网卡上，它的 NAT 规则会绕过主机的 INPUT 规则，ufw 也拦不住。在
  `DOCKER-USER` 链里拦掉，把 `eth0` 换成公网网卡并持久化；或者用云厂商的安全组，只放行 SSH 和 2027（或反向代理的 443）。

  ```bash
  sudo iptables -I DOCKER-USER -i eth0 -p tcp -m conntrack --ctorigdstport 40000:49151 --ctdir ORIGINAL -j DROP
  ```

- **密钥**：`.env` 的权限设为 600。数据库里以明文保存每个 assistant 的网关 key，数据库的访问权限和备份同样要严格控制。

## 运维

| 事项 | 命令 |
|---|---|
| 更新 | `git pull && docker compose up -d --build` |
| 日志 | `docker compose logs -f codex`、`docker compose logs -f opensandbox-server`，单个沙箱用 `docker logs <container>` |
| 重启 | `docker compose restart codex` |
| 备份 | `pg_dump --schema=codex`，以及每个 assistant 的卷 `agentos-codex-<assistant_id>` |

- 重启 codex 时，进行中的运行有 30 秒收尾，没完成的放回队列，重启后重新开始；等待答复的请求保存在沙箱里，不受影响。
- `uv.lock` 里的 `openai-codex-cli-bin` 升级后，`docker-compose.yml` 里 `CODEX_VERSION` 的默认值要跟着改。旧镜像的沙箱会在下次
  运行时被替换，卷里的工作区和会话保留，其中等待答复的请求丢失。

## 排障

| 现象 | 处理 |
|---|---|
| `required variable OPEN_SANDBOX_API_KEY is missing a value` | 在 `.env` 所在的仓库根目录运行 `docker compose`。 |
| `docker compose up` 没有启动 codex | `.env` 里设 `COMPOSE_PROFILES=server`。 |
| 启动日志里有 `no schema has been selected to create in` | 数据库里还没建 `codex` schema。 |
| 启动日志里有 `API_KEY` 的校验错误 | `API_KEY` 至少 32 位。 |
| 请求返回 401 `Missing or invalid x-api-key header` | 请求头带上 `x-api-key: <API_KEY>`。 |
| 连不上数据库或 Redis | `DATABASE_URI` 和 `REDIS_URI` 要写宿主机能访问的地址。 |
| 运行报 `SandboxApiException`，OpenSandbox 日志里有 `images/<id>/json` 404 | 同一标签的沙箱镜像重建过。`docker rm -f` 旧的 `sandbox-<id>` 和 `sandbox-egress-<id>` 容器，下次运行会重建。 |
| 沙箱启动时 `skills` 挂载失败 | 先建好 `SANDBOX_MOUNT_PATH` 下这个 assistant 的 skills 目录。 |
| 沙箱一直不就绪，egress sidecar 的就绪检查失败 | 检查 `docker-compose.yml` 里 opensandbox-server 的 `extra_hosts` 和 `host_ip`。 |
| 发往 `127.0.0.1` 的请求走了代理 | 设了 `HTTP_PROXY` 或 `HTTPS_PROXY` 时，加上 `NO_PROXY=127.0.0.1,localhost`。 |
| 运行因连接网关出错而中止 | 服务器要能访问 `gateway.url` 的主机；Codex 要访问的其他主机加进 `egress`。 |
