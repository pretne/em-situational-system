# Docker 生产部署检查清单

## ✅ 已实现的功能

### 1. 多阶段构建 (Multi-stage Build)
- **backend/Dockerfile**: 使用 builder 和 runtime 两个阶段
  - builder 阶段安装所有依赖
  - runtime 阶段只复制必要的文件，减小镜像大小
  - 优化后的生产镜像不含构建工具

### 2. 完整的 Docker Compose 编排
- **docker-compose.yml**: 包含所有微服务
  - API (FastAPI)
  - Web (Nginx 反向代理)
  - PostgreSQL (数据库)
  - Redis (缓存/状态存储)

### 3. 网络隔离
- 所有服务在专用的 `ems_network` 桥接网络中
- 容器间可以通过服务名通信
- 只暴露必要的端口到宿主机

### 4. 健康检查 (Health Checks)
- **API**: HTTP GET /health (已实现，返回详细状态信息)
- **Web**: HTTP GET / (Nginx 服务)
- **PostgreSQL**: pg_isready 命令检查
- **Redis**: redis-cli ping 命令检查
- docker-compose 会等待依赖服务健康后再启动

### 5. 持久化存储
- **pgdata**: PostgreSQL 数据卷（命名卷）
- **redisdata**: Redis 数据卷（AOF 持久化）
- **./data**: 应用数据目录（挂载到容器）

### 6. 自动重启策略
- 所有服务配置 `restart: unless-stopped`
- 容器崩溃会自动重启
- 仅当用户主动停止时才不重启

### 7. 环境配置管理
- **.env.docker**: 生产环境变量配置文件
- **.env.docker.example**: 配置模板
- 支持：Python 镜像配置、包索引、数据库密码、端口映射等

### 8. Nginx 反向代理
- **frontend/nginx.conf**: 完整的 Nginx 配置
  - 静态文件缓存策略 (7 天)
  - Gzip 压缩
  - API 反向代理（支持 WebSocket 升级）
  - 请求头转发 (X-Real-IP, X-Forwarded-For, 等)
  - 请求体大小限制 (100MB)

### 9. 便利的管理脚本
- **docker.sh**: 一键命令脚本
  - up/down: 启停服务
  - logs: 查看日志
  - shell-api/shell-db: 进入容器
  - build/rebuild: 构建镜像
  - clean: 完全清理

### 10. 文档和指南
- **docs/DOCKER_DEPLOY.md**: 详细的部署指南
- **scripts/init.sql**: 数据库初始化脚本

---

## 🚀 快速开始

### 第 1 步：配置环境
```bash
# 复制并编辑配置文件
cp .env.docker.example .env.docker

# 编辑关键配置
# - POSTGRES_PASSWORD=<替换为强密码>
# - DATABASE_URL=postgresql://ems:<密码>@postgres:5432/ems
```

### 第 2 步：启动服务
```bash
# 方式 1：使用脚本 (推荐)
chmod +x docker.sh
./docker.sh up

# 方式 2：直接使用 docker-compose
docker-compose --env-file .env.docker up -d
```

### 第 3 步：验证服务
```bash
# 查看容器状态
./docker.sh ps

# 或
docker-compose --env-file .env.docker ps

# 输出示例：
# NAME                 STATUS              PORTS
# ems_web             Up 2 minutes        0.0.0.0:80->80/tcp
# ems_api             Up 2 minutes        0.0.0.0:8000->8000/tcp
# ems_postgres        Up 2 minutes        0.0.0.0:5432->5432/tcp
# ems_redis           Up 2 minutes        0.0.0.0:6379->6379/tcp
```

### 第 4 步：访问应用
```
- 前端: http://localhost
- API 文档: http://localhost:8000/docs
- API 根路径: http://localhost:8000/
```

---

## 🔒 安全建议

### 1. 密码管理
```bash
# 生成强密码
openssl rand -base64 32

# 在 .env.docker 中使用
POSTGRES_PASSWORD=<生成的密码>
REDIS_PASSWORD=<生成的密码>
```

### 2. 网络安全
- 生产环境建议配置防火墙，只开放必要端口
- 使用 SSL/TLS 反向代理（e.g., 在 Nginx 前面加一层）
- 配置 CORS 白名单（目前允许所有源）

### 3. 镜像安全
- 定期更新基础镜像
- 扫描镜像漏洞: `docker scan <image-name>`
- 使用私有镜像仓库

### 4. 数据库安全
- 定期备份 PostgreSQL 数据
- 配置访问权限
- 启用 SSL 连接（可选）

---

## 📊 性能优化建议

### 1. 数据库优化
```bash
# 在 .env.docker 中调整 PostgreSQL 参数
POSTGRES_INITDB_ARGS=-c shared_buffers=512MB -c max_connections=500
```

### 2. API 性能
```bash
# backend/Dockerfile 中，增加 worker 数量
CMD ["uvicorn", "app.main:app", "--host", "0.0.0.0", "--port", "8000", "--workers", "4"]

# 根据 CPU 核心数调整 workers 数量 (通常: CPU核心数 * 2 + 1)
```

### 3. Nginx 优化
```nginx
# 已在 frontend/nginx.conf 中配置：
- gzip 压缩（减小传输大小）
- 静态文件缓存（减少网络请求）
- keepalive 连接（复用连接）
```

### 4. 容器资源限制
```yaml
# 在 docker-compose.yml 中添加资源限制
services:
  api:
    deploy:
      resources:
        limits:
          cpus: '2'
          memory: 4G
        reservations:
          cpus: '1'
          memory: 2G
```

---

## 🔍 监控和日志

### 1. 查看日志
```bash
# 所有服务日志
./docker.sh logs

# 特定服务日志
./docker.sh logs-api
./docker.sh logs-web
./docker.sh logs-db

# 实时跟踪日志
docker-compose --env-file .env.docker logs -f
```

### 2. 容器资源监控
```bash
# 查看容器的 CPU、内存、网络使用
docker stats

# 持续监控
docker stats --no-stream=false
```

### 3. 集成监控系统
建议集成以下监控工具：
- **Prometheus**: 时间序列数据库
- **Grafana**: 可视化仪表板
- **ELK Stack**: 日志聚合
- **Jaeger**: 分布式追踪

---

## 🐛 故障排查

### 问题 1：容器无法启动
```bash
# 查看详细错误日志
docker-compose --env-file .env.docker logs api

# 常见原因：
# - 依赖服务未启动：检查 depends_on 条件
# - 环境变量错误：检查 .env.docker 配置
# - 镜像构建失败：运行 docker build -t ems:api ./backend
```

### 问题 2：数据库连接失败
```bash
# 验证数据库服务运行
./docker.sh ps

# 测试连接
docker-compose --env-file .env.docker exec postgres psql -U ems -d ems -c "SELECT version();"

# 检查密码和连接字符串是否匹配
cat .env.docker | grep -E "(POSTGRES|DATABASE_URL)"
```

### 问题 3：API 无法连接到数据库
```bash
# 进入 API 容器测试连接
./docker.sh shell-api
python -c "from sqlalchemy import create_engine; engine = create_engine(os.getenv('DATABASE_URL'))"
```

### 问题 4：磁盘空间不足
```bash
# 清理未使用的镜像和卷
docker system prune -a

# 查看卷大小
docker volume ls -q | xargs docker volume inspect | grep -E '(Name|Mountpoint)'
```

---

## 📈 扩展和升级

### 1. 添加新服务
在 docker-compose.yml 中添加新的服务定义，确保：
- 配置网络连接
- 添加健康检查
- 配置持久化卷（如需要）

### 2. 版本升级
```bash
# 重新构建镜像
./docker.sh rebuild

# 启动新版本
./docker.sh down
./docker.sh up
```

### 3. 数据库迁移
```bash
# 保留数据的迁移
docker-compose --env-file .env.docker down  # 保留卷
docker-compose --env-file .env.docker up -d

# 数据会在 pgdata 卷中保留
```

---

## 📝 检查清单

- [ ] 配置了 .env.docker 文件
- [ ] 设置了强密码 (POSTGRES_PASSWORD)
- [ ] 服务能够正常启动
- [ ] 所有容器都显示为 healthy
- [ ] 能访问前端和 API
- [ ] 日志输出正常（无错误）
- [ ] 备份数据库数据
- [ ] 配置了监控/日志系统
- [ ] 文档已更新

---

## 更新记录

| 日期 | 版本 | 变更 |
|------|------|------|
| 2026-06-25 | 1.0 | 初始版本，包含完整的生产级 Docker 配置 |
