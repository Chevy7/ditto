# Ditto 容器部署

该目录描述单机、单进程（`--workers 1`）、loopback-only 的 Ditto 单镜像全栈部署（FastAPI + 嵌入式 APScheduler 3.11 + 内嵌静态 Web 产物，零生产 JS 运行时、零 CORS 跨域）。官方发布镜像支持双架构（`linux/amd64` 与 `linux/arm64`）并推送至 `ghcr.io/chevy7/ditto`。生产 compose 不隐式构建，也不接受 `latest` 作为默认值：调用方必须通过 `DITTO_IMAGE` 提供已验证的镜像引用，推荐 `ghcr.io/chevy7/ditto:vX.Y.Z@sha256:<digest>`。

## 本地开发构建与验证

镜像直接内嵌预构建的 `apps/web/dist` 至 `/opt/ditto/web`，本地构建前先编译一次前端：

```bash
task web-build
docker build --pull -f deploy/docker/Dockerfile -t ditto:dev .
docker run --rm \
  --env TUSHARE_TOKEN='<runtime-token>' \
  -p 127.0.0.1:8100:8000 \
  ditto:dev
curl --fail http://127.0.0.1:8100/readyz
curl --fail http://127.0.0.1:8100/
```

默认本地构建使用 `ARG ENVIRONMENT=development` 以便零构建参数快速验真；正式发布与 `task artifact-gate` 显式传入 `--build-arg ENVIRONMENT=production` 与完整 cohort 身份元数据。镜像使用固定 digest 的多架构 builder/runtime base，最终进程以 `65532:65532` 运行，容器内不含 `uv`、Node 或 shell。

## Compose

创建并授权持久目录：

```bash
sudo install -d -o 65532 -g 65532 \
  /opt/ditto/state \
  /opt/ditto/cache \
  /opt/ditto/logs
```

启动时必须提供不可变镜像身份：

```bash
DITTO_IMAGE='ghcr.io/chevy7/ditto:v0.1.0@sha256:<digest>' \
  TUSHARE_TOKEN='<runtime-token>' \
  docker compose -f deploy/docker/docker-compose.yml up -d
```

宿主端口默认只绑定 `127.0.0.1:8100`（容器内部监听 `8000`，可通过 `DITTO_HOST_PORT` 覆写宿主机映射端口），浏览器直接访问 `http://127.0.0.1:8100` 即可同源使用完整工作台。

## 运行时目录契约

| 变量 | 容器路径 | 用途 |
|---|---|---|
| `DITTO_CONFIG_ROOT` | `/opt/ditto` | 包含 `config/<environment>` 的只读配置根 |
| `DITTO_STATE_ROOT` | `/var/lib/ditto` | 五域持久状态根：`workstation/`（RPO=0 用户账本与研究态）、`reference/`（RPO=0 证券主档与日历）、`catalog/`（数据湖编目）、`lake/`（Parquet 黄金湖）、`runtime/`（进程锁与调度水位）及本地热备归档（详见 [ADR 0024](../../docs/adr/0024-five-domain-storage-layout-three-sqlite-and-metadata-retirement.md)） |
| `DITTO_CACHE_ROOT` | `/var/cache/ditto` | 可丢弃缓存 |
| `DITTO_LOG_DIR` | `/var/log/ditto` | 应用日志 |
| `DITTO_WEB_DIST_DIR` | `/opt/ditto/web` | 内嵌静态 Web 产物目录（支持 SPA 路由回退与同源 `ditto-runtime-config.json`） |

旧 `DITTO_DATA_ROOT` 不再由部署层设置，仅保留应用内过渡兼容。原独立 `ditto-job`（Prefect）服务与 `PREFECT_HOME` 已按 [ADR 0022](../../docs/adr/0022-engineering-sealoff-single-package-pnpm-and-embedded-scheduler.md) 下线。

## 探针与安全边界

- `/` 与所有前端子路由由同进程直接提供静态 `index.html` 与 `/ditto-runtime-config.json`（`apiOrigin: ""`，同源零 CORS）。
- `/healthz` 表示进程存活并报告真实 `scheduler` / `backup` 特性状态。
- `/readyz` 真实校验启动完成、config/state/cache、3 套 SQLite 连通性（`workstation_db` / `reference_db` / `lake_catalog_db`）、APScheduler 心跳与生产数据源凭证；文档占位值不会获得 production readiness。
- 根文件系统只读；state、cache、logs 和 `/tmp` 是显式可写边界。
- `no-new-privileges` 开启，镜像无 root 运行入口。

查看状态：

```bash
DITTO_IMAGE='ghcr.io/chevy7/ditto:v0.1.0@sha256:<digest>' \
  TUSHARE_TOKEN='<runtime-token>' \
  docker compose -f deploy/docker/docker-compose.yml ps
curl --fail http://127.0.0.1:8100/readyz
```
