# fund-data-manager 后端镜像(2026-12-20, 部署 v1)
# 构建(仓库根): docker build -f backend/Dockerfile -t funddm-api backend/
# 运行: docker compose up -d (compose 挂载本机 config/settings.yaml + data + logs)
FROM python:3.12-slim

WORKDIR /app

COPY requirements.txt .
RUN pip install --no-cache-dir -r requirements.txt

COPY funddm ./funddm
COPY alembic ./alembic
COPY alembic.ini .
COPY scripts ./scripts

EXPOSE 8100
CMD ["uvicorn", "funddm.api.app:app", "--host", "0.0.0.0", "--port", "8100"]
