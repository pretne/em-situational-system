# Docker 部署运行指南

本文说明如何用 Docker Compose 启动本项目的一体化运行环境。Compose 会启动四个服务：

- `web`: Nginx 静态前端与 API 反向代理，默认监听宿主机 `80` 端口。
- `api`: FastAPI 后端，默认监听宿主机 `8000` 端口。
- `postgres`: PostgreSQL 16，保存实验元数据。
- `redis`: Redis 7，保存实验进度与临时状态。

## 1. 前置条件

- 已安装 Docker Desktop 或 Docker Engine。
- `docker compose version` 能正常输出版本。
- 当前目录是项目根目录：`em-situational-system`。

在 Windows PowerShell 中建议使用：

```powershell
docker compose version
```

在 Linux/macOS 中建议使用：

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

至少修改以下两项：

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

Redis 默认不设置密码，适合本机开发。如果要设置密码，需要同时修改：

```env
REDIS_PASSWORD=your-redis-password
REDIS_URL=redis://:your-redis-password@redis:6379/0
```

## 3. 启动服务

Windows：

```powershell
.\docker.bat up
```

Linux/macOS：

```bash
chmod +x ./docker.sh
./docker.sh up
```

也可以直接使用 Docker Compose：

```powershell
docker compose --env-file .env.docker up -d --build
```

启动完成后查看状态：

```powershell
docker compose --env-file .env.docker ps
```

## 4. 访问地址

默认端口下：

- Web 页面: http://127.0.0.1/
- API 根路径: http://127.0.0.1:8000/
- API 文档: http://127.0.0.1:8000/docs
- API 健康检查: http://127.0.0.1:8000/health
- Web 健康检查: http://127.0.0.1/health

如果修改了 `WEB_PORT` 或 `API_PORT`，请使用对应端口访问。

## 5. 常用命令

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
docker compose --env-file .env.docker logs -f api
docker compose --env-file .env.docker restart api
docker compose --env-file .env.docker down
```

## 6. 数据与持久化

- `pgdata`: PostgreSQL 命名卷，保存数据库数据。
- `redisdata`: Redis 命名卷，保存 AOF 持久化文件。
- `./data:/data`: 项目数据目录挂载到 API 容器，保存场景、知识库、实验输出等。

停止服务但保留数据：

```powershell
docker compose --env-file .env.docker down
```

停止服务并删除数据库/Redis 持久化数据：

```powershell
docker compose --env-file .env.docker down -v
```

## 7. 离线或内网部署

`.env.docker.example` 支持替换基础镜像和 Python 包镜像源：

```env
PYTHON_BASE_IMAGE=registry.example.com/library/python:3.11-slim
POSTGRES_IMAGE=registry.example.com/library/postgres:16-alpine
REDIS_IMAGE=registry.example.com/library/redis:7-alpine
PIP_INDEX_URL=https://pypi.example.com/simple
```

如果完全离线，可把 Python wheel 包放入 `backend/wheels/`。后端 Dockerfile 检测到该目录有 wheel 文件时，会使用 `--no-index --find-links=/tmp/wheels` 安装依赖。

更多离线细节见 `docs/DOCKER_OFFLINE.md`。

## 8. 故障排查

渲染最终 Compose 配置：

```powershell
.\docker.bat config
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
- Redis 设置密码后后端连不上：确认 `REDIS_URL` 使用 `redis://:password@redis:6379/0`。
- 拉取镜像失败：配置镜像源，或按 `docs/DOCKER_OFFLINE.md` 准备离线镜像和 wheel 包。
