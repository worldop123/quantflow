.PHONY: help dev up down stop restart logs build ps test lint format typecheck \
        frontend-install frontend-dev frontend-build frontend-lint \
        backend-install backend-dev backend-lint backend-test \
        db-shell redis-shell kafka-topics clean prune

SHELL := /bin/sh

help: ## 显示所有可用命令
	@awk 'BEGIN {FS = ":.*?## "} /^[a-zA-Z_-]+:.*?## / {printf "  \033[36m%-20s\033[0m %s\n", $$1, $$2}' $(MAKEFILE_LIST)

# ---------- Docker Compose ----------
dev: ## 启动全部服务(后台)
	docker compose up -d

up: ## 启动全部服务(前台)
	docker compose up

down: ## 停止并移除容器
	docker compose down

stop: ## 停止容器(不删除)
	docker compose stop

restart: ## 重启全部服务
	docker compose restart

logs: ## 跟踪日志(全部服务)
	docker compose logs -f --tail=200

build: ## 构建/拉取镜像
	docker compose build

ps: ## 查看服务状态
	docker compose ps

# ---------- 测试与质量 ----------
test: backend-test frontend-test ## 运行全部测试

lint: backend-lint frontend-lint ## Lint 全部代码

format: ## 格式化后端代码(ruff)
	cd backend && uv run ruff format .

typecheck: ## 后端类型检查(mypy)
	cd backend && uv run mypy .

# ---------- Frontend ----------
frontend-install: ## 安装前端依赖
	cd frontend && pnpm install

frontend-dev: ## 本地启动前端
	cd frontend && pnpm dev

frontend-build: ## 构建前端
	cd frontend && pnpm build

frontend-lint: ## 前端 Lint
	cd frontend && pnpm lint

frontend-test: ## 前端测试
	cd frontend && pnpm test || true

# ---------- Backend ----------
backend-install: ## 安装后端依赖(uv sync)
	cd backend && uv sync

backend-dev: ## 本地启动后端(端口 8000,与 docker-compose/.env 对齐)
	cd backend && uv run uvicorn main:app --reload --host 0.0.0.0 --port 8000

backend-lint: ## 后端 Lint + 类型检查
	cd backend && uv run ruff check . && uv run mypy .

backend-test: ## 后端测试
	cd backend && uv run pytest ../tests/backend -v

# ---------- 数据库 / 中间件 ----------
db-shell: ## 进入 PostgreSQL shell
	docker compose exec postgres psql -U $${POSTGRES_USER:-cc} -d $${POSTGRES_DB:-cc}

redis-shell: ## 进入 Redis CLI
	docker compose exec redis redis-cli

kafka-topics: ## 列出 Kafka topics(需 kcat 或 bitnami 工具)
	docker compose exec kafka kafka-topics.sh --bootstrap-server localhost:9092 --list

# ---------- 清理 ----------
clean: ## 停止并删除容器与卷
	docker compose down -v
	find . -type d -name __pycache__ -prune -exec rm -rf {} + 2>/dev/null || true
	rm -rf frontend/.next backend/.pytest_cache backend/.mypy_cache backend/.ruff_cache || true

prune: clean ## 清理并删除 node_modules / .venv
	rm -rf frontend/node_modules backend/.venv || true
