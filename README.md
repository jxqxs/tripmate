# TripMate 产品包

TripMate 是一个本地运行的旅行伴侣与手账应用：FastAPI 后端、React/Vite 前端、PostgreSQL 与 Redis，支持旅行规划、伴侣对话、记忆偏好、路线推荐、手账生成与导出。

本包为干净的产品源码与测试包，不包含任务书、历史验收证据、本地数据、依赖目录和构建产物。

## 目录

- `app/`：后端产品代码，`app/r9/` 为路线推荐纯计算包
- `web/`：前端源码（`src/`、`public/`、配置与依赖清单）
- `migrations/`：数据库迁移脚本
- `assets/`：字体等静态资源
- `document/`：配置模板、技术/需求文档与离线资料包（不含真实 `.env`）
- `docker/`、`docker-compose.yml`：本地 PostgreSQL（pgvector）与 Redis
- `tests/`：按产品模块编号顺序执行的干净测试（见 `tests/README.md`）
- `tools/`：测试使用的共享夹具与适配器（见 `tools/README.md`）

## 配置

1. 复制 `docker.env.example` 为 `docker.env`，填写数据库和 Redis 密码。
2. 复制 `document/.env.example` 为 `document/.env`，填写 `DATABASE_URL`、`REDIS_URL`、`TM_SESSION_SECRET` 等变量。
   变量与 `docker-compose.yml` 中端口对应：PostgreSQL `127.0.0.1:5433`，Redis `127.0.0.1:6380`。

不要提交或打包真实 `.env`、`docker.env` 和任何密钥。

## 启动

```bash
docker compose up -d
python -m pip install -r requirements.txt
alembic upgrade head
python -m uvicorn app.main:app --host 127.0.0.1 --port 8011
```

前端：

```bash
cd web
npm install
npm run dev
```

默认配置为 `M00 + fixture`；按 `document/config.ini` 或环境变量切换阶段与档位。`fixture` 档禁止外网访问。

## 测试

```bash
python -m pytest tests/product -v
```

测试只使用本地隔离的 PostgreSQL/Redis 与 fixture 传输，结果写入 `var/test-artifacts/`。

## 未包含

- `local/`：任务包、历史验收证据、归档脚本与交付物
- `var/`：本地运行数据、私有目录与指标
- `web/node_modules/`、`web/dist/`：前端依赖与构建产物
- `.env`、`docker.env`：真实凭据
- `__pycache__/`、`.pytest_cache/` 等缓存
