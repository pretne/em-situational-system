# 星间星地频轨电磁干扰态势感知与预测系统

低轨卫星电磁干扰态势感知与预测原型系统，包含后端仿真服务、实验评测能力与前端可视化界面。

## 快速启动

### 本地启动

```powershell
cd backend
pip install -r requirements.txt
python -m uvicorn app.main:app --host 127.0.0.1 --port 8000 --reload
```

访问：

- 前端页面: [http://127.0.0.1:8000/static/index.html](http://127.0.0.1:8000/static/index.html)
- API 文档: [http://127.0.0.1:8000/docs](http://127.0.0.1:8000/docs)
- 健康检查: [http://127.0.0.1:8000/health](http://127.0.0.1:8000/health)

### Docker 启动

```powershell
docker compose up -d --build
```

如果 Docker 无法联网，请看 DOCKER_OFFLINE.md。

## 项目结构

```text
em-situational-system/
├─ backend/            # FastAPI 后端与仿真逻辑
├─ frontend/static/    # 前端静态页面
├─ data/scenarios/     # 场景配置
├─ schemas/            # JSON Schema
├─ docs/               # 文档
└─ docker-compose.yml
```
