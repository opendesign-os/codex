# 部署

在 amd64 的 Linux 服务器上用 Docker Compose 部署（`high` 档镜像里的 Google Chrome 只有 amd64 版）。需要 Docker Engine 25+、
Compose 2.23.1+，以及外部的 PostgreSQL 和 Redis 5+；构建时要能访问 Docker Hub、ghcr.io、Debian、PyPI、npm 和 dl.google.com，
运行时要能访问模型网关。

## 1. 准备

```bash
git clone https://github.com/opendesign-os/codex.git
cd codex

# 在外部 PostgreSQL 上建 schema，表由服务启动时创建
psql 'postgresql://<用户>:<密码>@<主机>:5432/<库>' -c 'CREATE SCHEMA codex;'

# 挡住沙箱端口的公网访问；eth0 换成公网网卡，并持久化规则
sudo iptables -I DOCKER-USER -i eth0 -p tcp -m conntrack --ctorigdstport 40000:49151 --ctdir ORIGINAL -j DROP
```

## 2. 配置 `.env`

```bash
cp .env.example .env
chmod 600 .env
vi .env
```

| 变量 | 填法 |
|---|---|
| `DATABASE_URI` | `postgresql://<用户>:<密码>@<主机>:5432/<库>?options=-csearch_path%3Dcodex`；密码里有 `@`、`:`、`/`、`#`、`?`、`%` 时先 URL 编码 |
| `REDIS_URI` | `redis://<主机>:6379/<库号>` |
| `API_KEY`、`OPEN_SANDBOX_API_KEY` | 各用 `openssl rand -hex 32` 生成一个 |
| `SANDBOX_MOUNT_PATH` | 宿主机上的 Linux 绝对路径，如 `/srv/codex`，不存在时自动创建 |
| `COMPOSE_PROFILES` | `server` |
| `BUILD_PROXY` | 构建要走代理时填，否则留空 |

服务跑在宿主机网络上，`DATABASE_URI`、`REDIS_URI` 里的 `127.0.0.1` 指的就是宿主机。

## 3. 启动

```bash
docker compose --profile sandbox build
docker compose up -d --build --wait
curl -s http://127.0.0.1:2027/ok
```

第一条构建三个 harness 的 `low`、`medium`、`high` 九个沙箱镜像，只出镜像、不起容器，共约 7 GB 磁盘（同一 harness 的三档共用
底层，每个 `high` 多 1.4 GB 的 Chrome）；沙箱在 assistant 第一次对话时才创建。
`--wait` 等到 `opensandbox-server` 和 `codex` 健康后返回，起不来时看 `docker compose logs codex`。

## 4. 配置 assistant

三个系统 assistant（`assistant_id` 写图名）由服务启动时创建，不能用 API 改。在外部 PostgreSQL 上执行下面的 SQL：不存在就创建，
已存在就更新它们的 context，并各记一个新版本。执行前把网关、key 和模型换掉，context 的字段见 README「Assistant」：

```sql
WITH input (assistant_id, graph_id, description, context) AS (
  VALUES
    ('f8f5e886-a5d1-5e80-8aab-644bfb974d07', 'codex',
     'Codex through codex-acp, in one OpenSandbox sandbox per assistant, an ACP session and workspace per thread',
     '{"gateway": {"url": "https://<OpenAI 兼容网关>/v1", "key": "<key>", "protocol": "openai"}, "model": {"name": "<模型>"}}'::jsonb),
    ('c8812d71-ac6b-520d-980f-ff1930047ec7', 'claude',
     'Claude Code through claude-agent-acp, in one OpenSandbox sandbox per assistant, an ACP session and workspace per thread',
     '{"gateway": {"url": "https://<Anthropic 兼容网关>/v1", "key": "<key>", "protocol": "anthropic"}, "model": {"name": "<模型>"}}'::jsonb),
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

指令、MCP、skill 和插件用 README「Agent 配置」的文件接口上传。

## 5. 验证

```bash
for g in codex claude deepagents; do
  curl -s http://127.0.0.1:2027/runs/wait -H 'x-api-key: <API_KEY>' -H 'Content-Type: application/json' \
    -d "{\"assistant_id\": \"$g\", \"input\": {\"messages\": [{\"role\": \"user\", \"content\": \"Reply with only OK.\"}]}}"
done
```

第一次要创建沙箱，比较慢；最后一条消息是 `OK` 即成功。然后检查沙箱：

```bash
S=$(docker ps --format '{{.Names}}' | grep -E '^sandbox-' | grep -v '^sandbox-egress-' | head -1)
docker exec $S cat /sys/fs/cgroup/memory.max /sys/fs/cgroup/cpu.max     # 4Gi 是 4294967296，2 核是 200000 100000
docker exec $S ls -a /etc/agent/home                                    # 生成的配置已挂进来
docker logs $S                                                          # bridge 和 agent 的日志
```

## 6. 对外访问

2027 端口不要直接对公网开放：用 HTTPS 反向代理转到 `http://127.0.0.1:2027`，云安全组只放行 22、80、443。

## 更新与备份

```bash
git pull && docker compose --profile sandbox build && docker compose up -d --build --wait

# 改了 bridge 而镜像标签没变时，删掉旧沙箱，下次运行重建（工作区会清空）
docker ps -a --format '{{.Names}}' | grep -E '^sandbox-' | xargs -r docker rm -f

# 删掉旧镜像：重建后失去标签的，以及 docker-compose.yml 已不再用的旧标签
docker image prune -f
docker images --format '{{.Repository}}:{{.Tag}}' | grep -E '^opensandbox-(codex|claude|deepagents):' \
  | grep -vxF "$(docker compose --profile sandbox config --images)" | xargs -r docker rmi

pg_dump 'postgresql://<用户>:<密码>@<主机>:5432/<库>' --schema=codex > codex.sql
sudo tar czf codex-files.tgz /srv/codex/assistants/*/files
```
