# 部署 codex

在 Linux 服务器上用 Docker Compose 部署。服务器要有 Docker Engine 25+ 和 Compose 插件 2.23.1+，以及已有的 PostgreSQL 和 Redis 5+；
构建时要能访问 Docker Hub、ghcr.io、Debian、PyPI 和 npm，运行时要能访问模型网关。

## 1. 准备

```bash
git clone https://github.com/opendesign-os/codex.git
cd codex

# 建 schema；PostgreSQL 在容器里时，把 psql '...' 换成 docker exec -i <容器名> psql -U <用户> -d <库>
psql 'postgresql://<用户>:<密码>@127.0.0.1:5432/<库>' -c 'CREATE SCHEMA codex;'

# assistant 目录
sudo mkdir -p /srv/codex/.agent

# 生成 API_KEY 和 OPEN_SANDBOX_API_KEY
openssl rand -hex 32
openssl rand -hex 32

# 挡住沙箱端口的公网访问；eth0 换成公网网卡，并持久化规则
sudo iptables -I DOCKER-USER -i eth0 -p tcp -m conntrack --ctorigdstport 40000:49151 --ctdir ORIGINAL -j DROP
```

## 2. 配置 `.env`

```bash
cp .env.example .env
chmod 600 .env
vi .env
```

```dotenv
DATABASE_URI=postgresql://<用户>:<密码>@127.0.0.1:5432/<库>?options=-csearch_path%3Dcodex
REDIS_URI=redis://127.0.0.1:6379/3
API_KEY=<第一个密钥>
OPEN_SANDBOX_API_KEY=<第二个密钥>
SANDBOX_MOUNT_PATH=/srv/codex
COMPOSE_PROFILES=server
BUILD_PROXY=
```

- `SANDBOX_MOUNT_PATH` 填 `/srv/codex`，不带 `.agent`：服务在它下面用 `.agent/<assistant_id>/`。必须是 Linux 绝对路径。
- `COMPOSE_PROFILES=server` 必填；不要设 `CODEX_VERSION`；能直接访问外网时 `BUILD_PROXY` 留空；值里有 `$` 的用单引号括起来。
- 数据库密码里有 `@`、`:`、`/`、`#`、`?`、`%` 时，先编码再填：
  `python3 -c "import getpass, urllib.parse; print(urllib.parse.quote(getpass.getpass('密码: '), safe=''))"`

## 3. 启动

```bash
docker compose up -d --build
docker ps -a                     # opensandbox-server 和 codex 为 healthy，opensandbox-codex 为 Exited (0)
curl -s http://127.0.0.1:2027/ok
docker compose logs codex        # 起不来时看日志
```

## 4. 配置系统 assistant

```bash
psql 'postgresql://<用户>:<密码>@127.0.0.1:5432/<库>' <<'SQL'
-- 粘贴 README「创建与修改」里的 SQL，gateway.url 填服务器能访问的地址
SQL
```

`AGENTS.md`、skills、MCP 和插件用 README「文件上传」的接口放进去，系统 assistant 的 id 是 `f8f5e886-a5d1-5e80-8aab-644bfb974d07`。

## 5. 验证

```bash
curl -s http://127.0.0.1:2027/runs/wait -H 'x-api-key: <API_KEY>' -H 'Content-Type: application/json' \
  -d '{"assistant_id": "codex", "input": {"messages": [{"role": "user", "content": "Reply with only OK."}]}}'
```

第一次要创建沙箱，比较慢；返回的最后一条消息是 `OK` 即成功。然后检查沙箱：

```bash
S=$(docker ps --format '{{.Names}}' | grep -E '^sandbox-' | grep -v '^sandbox-egress-' | head -1)
docker exec $S sh -c 'codex --version; node -v; git --version'          # 镜像里的工具
docker exec $S cat /sys/fs/cgroup/memory.max /sys/fs/cgroup/cpu.max     # 4Gi 是 4294967296，2 核是 200000 100000
docker exec $S ls /etc/codex                                            # assistant 目录已挂进来
docker exec $S printenv OPENAI_API_KEY                                  # 只能看到占位符，看不到真 key
docker exec $S curl -sS -o /dev/null -w '%{http_code}\n' https://registry.npmjs.org/   # 加进 sandbox.egress 后是 200
docker exec $S git ls-remote https://github.com/<owner>/<私有仓库>.git   # 配了 sandbox.git 后能列出分支
docker logs $S                                                          # app-server 日志
```

## 6. 对外访问

2027 端口不要直接对公网开放：用 HTTPS 反向代理转到 `http://127.0.0.1:2027`，云安全组只放行 22、80、443。

## 更新与备份

```bash
git pull && docker compose up -d --build

# 沙箱镜像改了而 CODEX_VERSION 没变时，删掉旧沙箱，下次运行重建（工作区会清空）
docker ps -a --format '{{.Names}}' | grep -E '^sandbox-' | xargs -r docker rm -f

pg_dump 'postgresql://<用户>:<密码>@127.0.0.1:5432/<库>' --schema=codex > codex.sql
sudo tar czf codex-agent.tgz /srv/codex/.agent
```
