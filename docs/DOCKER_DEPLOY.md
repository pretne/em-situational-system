# Docker 部署运行指南

本文说明如何用 Docker Compose 启动本项目的一体化运行环境。Compose 会启动四个服务：

- `web`: Nginx 静态前端与 API 反向代理，默认监听宿主机 `80` 端口。
- `api`: FastAPI 后端，默认监听宿主机 `8000` 端口。
- `postgres`: PostgreSQL 16，保存实验元数据。
- `redis`: Redis 7，保存实验进度与临时状态。

## 当前部署口径

默认一键启动只使用 `docker-compose.yml`。仓库不再保留会被 Compose 自动加载的 `docker-compose.override.yml`，避免普通 `docker compose up` 时把镜像内代码或静态文件覆盖掉。

开发调试需要源码和静态文件 bind mount 时，显式叠加 `docker-compose.dev.yml`：

```powershell
docker compose -f docker-compose.yml -f docker-compose.dev.yml --env-file .env.docker up -d --build
```

已对齐的主要风险：

- `api` 的 `DATA_DIR=/data` 与 `./data:/data` 挂载一致，容器内不再改写到 `/app/data`。
- `api` 的 `STATIC_DIR=/static` 与 `./frontend/static:/static:ro` 挂载一致，后端静态目录不会指向不存在的位置。
- `postgres` 的 `POSTGRES_INITDB_ARGS` 只保留 `initdb` 支持的参数；`shared_buffers`、`max_connections` 改由 Postgres 启动命令传入。
- Redis 未设置密码时使用 `redis://redis:6379/0`；设置密码时再改成 `redis://:password@redis:6379/0`。
- `docker.sh` 和 `docker.bat` 的 `health`、`shell-db` 会读取 `.env.docker` 中的端口、数据库用户和数据库名。
- API 健康检查使用 Python 标准库，Web 健康检查使用 Alpine 镜像自带的 `wget`，与镜像内容匹配。

## 1. 前置条件

- 已安装 Docker Desktop 或 Docker Engine。
- `docker compose version` 能正常输出版本。
- 当前目录是项目根目录：`em-situational-system`。

Windows PowerShell：

```powershell
docker compose version
```

Linux/macOS：

```bash
docker compose version
```

## 2. 创建环境文件

第一次启动前复制示例配置：

```powershell
Copy-Item .env.docker.example .env.docker
```

Linux/macOS：

```bash
cp .env.docker.example .env.docker
```

至少修改以下两项，并保持密码一致：

```env
POSTGRES_PASSWORD=your-local-password
DATABASE_URL=postgresql://ems:your-local-password@postgres:5432/ems
```

如果宿主机端口被占用，可以同步修改：

```env
WEB_PORT=8080
API_PORT=8001
POSTGRES_PORT=15432
REDIS_PORT=16379
```

Redis 默认不设置密码，适合本机开发：

```env
REDIS_PASSWORD=
REDIS_URL=redis://redis:6379/0
```

如果要设置 Redis 密码，需要同时修改：

```env
REDIS_PASSWORD=your-redis-password
REDIS_URL=redis://:your-redis-password@redis:6379/0
```

## 3. 一键启动

Windows：

```powershell
.\docker.bat up
```

Linux/macOS：

```bash
chmod +x ./docker.sh
./docker.sh up
```

直接使用 Docker Compose：

```powershell
docker compose -f docker-compose.yml --env-file .env.docker up -d --build
```

启动完成后查看状态：

```powershell
.\docker.bat ps
# or
docker compose -f docker-compose.yml --env-file .env.docker ps
```

## 4. 开发挂载启动

开发时如需修改本地源码后立即反映到容器内，使用：

```powershell
.\docker.bat up-dev
```

Linux/macOS：

```bash
./docker.sh up-dev
```

该模式会额外挂载：

- `./backend:/app`
- `./frontend/static:/usr/share/nginx/html:ro`

生产或演示启动不要使用 `up-dev`，直接使用 `up`。

## 5. 访问地址

默认端口下：

- Web 页面: http://127.0.0.1/
- API 根路径: http://127.0.0.1:8000/
- API 文档: http://127.0.0.1:8000/docs
- API 健康检查: http://127.0.0.1:8000/health
- Web 健康检查: http://127.0.0.1/health

如果修改了 `WEB_PORT` 或 `API_PORT`，请使用对应端口访问，或运行：

```powershell
.\docker.bat health
```

## 6. 常用命令

Windows：

```powershell
.\docker.bat ps
.\docker.bat logs api
.\docker.bat health
.\docker.bat down
```

Linux/macOS：

```bash
./docker.sh ps
./docker.sh logs api
./docker.sh health
./docker.sh down
```

直接使用 Compose：

```powershell
docker compose -f docker-compose.yml --env-file .env.docker logs -f api
docker compose -f docker-compose.yml --env-file .env.docker restart api
docker compose -f docker-compose.yml --env-file .env.docker down
```

## 7. 数据与持久化

- `pgdata`: PostgreSQL 命名卷，保存数据库数据。
- `redisdata`: Redis 命名卷，保存 AOF 持久化文件。
- `./data:/data`: 项目数据目录挂载到 API 容器，保存场景、知识库、实验输出等。
- `./frontend/static:/static:ro`: 前端静态文件只读挂载给 API，保证 `STATIC_DIR=/static` 可用。

停止服务但保留数据：

```powershell
docker compose -f docker-compose.yml --env-file .env.docker down
```

停止服务并删除数据库/Redis 持久化数据：

```powershell
docker compose -f docker-compose.yml --env-file .env.docker down -v
```

## 8. 离线或内网部署

`.env.docker.example` 支持替换基础镜像和 Python 包镜像源：

```env
PYTHON_BASE_IMAGE=registry.example.com/library/python:3.11-slim
POSTGRES_IMAGE=registry.example.com/library/postgres:16-alpine
REDIS_IMAGE=registry.example.com/library/redis:7-alpine
NGINX_BASE_IMAGE=registry.example.com/library/nginx:1.27-alpine
PIP_INDEX_URL=https://pypi.example.com/simple
```

如果完全离线，可把 Python wheel 包放入 `backend/wheels/`。后端 Dockerfile 检测到该目录有 wheel 文件时，会使用 `--no-index --find-links=/tmp/wheels` 安装依赖。

更多离线细节见 `docs/DOCKER_OFFLINE.md`。

## 9. 故障排查

渲染最终 Compose 配置：

```powershell
.\docker.bat config
```

渲染开发叠加配置：

```powershell
.\docker.bat config-dev
```

查看后端日志：

```powershell
.\docker.bat logs api
```

进入 API 容器：

```powershell
.\docker.bat shell-api
```

进入数据库：

```powershell
.\docker.bat shell-db
```

常见问题：

- 端口占用：修改 `.env.docker` 中的 `WEB_PORT`、`API_PORT`、`POSTGRES_PORT` 或 `REDIS_PORT`。
- 数据库认证失败：确认 `POSTGRES_PASSWORD` 与 `DATABASE_URL` 中的密码一致。
- Redis 设置密码后后端连不上：确认 `REDIS_PASSWORD` 和 `REDIS_URL=redis://:password@redis:6379/0` 同时修改。
- Postgres 首次初始化失败：确认 `POSTGRES_INITDB_ARGS` 只填写 `initdb` 支持的参数，运行期参数使用 `POSTGRES_SHARED_BUFFERS` 和 `POSTGRES_MAX_CONNECTIONS`。
- 拉取镜像失败：配置镜像源，或按 `docs/DOCKER_OFFLINE.md` 准备离线镜像和 wheel 包。
- 直接 `docker compose up` 行为不一致：确认仓库根目录没有旧的 `docker-compose.override.yml`；开发挂载请显式使用 `docker-compose.dev.yml`。
