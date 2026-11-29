#!/usr/bin/env bash
# ==============================================================================
# PyTravel-Harness 线上服务器无损增量升级脚本（保留 PG/Redis 数据与现有 .env 密钥）
# 适用场景：服务器上已运行旧版本容器，覆盖新代码后执行本脚本完成升级。
# ==============================================================================
set -euo pipefail

echo "==> [1/4] 增量检查并修补 .env 配置（保留现有密钥与数据库密码）..."
if [[ ! -f ".env" ]]; then
  echo "未检测到现有 .env，请先执行 ./scripts/deploy_ecs.sh 进行首次部署。"
  exit 1
fi

python3 - <<'PY'
import secrets
from pathlib import Path

env_path = Path(".env")
lines = env_path.read_text(encoding="utf-8").splitlines()
updated_lines = []
keys_seen = set()

for line in lines:
    stripped = line.strip()
    if stripped and not stripped.startswith("#") and "=" in stripped:
        k, v = stripped.split("=", 1)
        k = k.strip()
        keys_seen.add(k)
        if k == "LLM_MAIN_MODEL" and v.strip() in {"qwen-max"}:
            line = "LLM_MAIN_MODEL=qwen4-max"
        elif k == "LLM_FAST_MODEL" and v.strip() in {"qwen-turbo", "qwen-flash"}:
            line = "LLM_FAST_MODEL=qwen3.8-flash"
        elif k == "LLM_VISION_MODEL" and v.strip() in {"qwen-vl-max"}:
            line = "LLM_VISION_MODEL=qwen4-max"
        elif k == "EMBEDDING_MODEL" and v.strip() in {"text-embedding-v3"}:
            line = "EMBEDDING_MODEL=text-embedding-v4"
    updated_lines.append(line)

additions = []
if "STORAGE_PROVIDER" not in keys_seen:
    additions.append("STORAGE_PROVIDER=minio")
if "MINIO_ROOT_USER" not in keys_seen:
    additions.append("MINIO_ROOT_USER=pytravel_minio")
if "MINIO_ROOT_PASSWORD" not in keys_seen:
    additions.append(f"MINIO_ROOT_PASSWORD={secrets.token_hex(16)}")
if "OSS_BUCKET" not in keys_seen:
    additions.append("OSS_BUCKET=pytravel-attachments")

if additions:
    updated_lines.append("")
    updated_lines.append("# --- v1.2 MinIO 对象存储增量配置 ---")
    updated_lines.extend(additions)

env_path.write_text("\n".join(updated_lines) + "\n", encoding="utf-8")
print("已安全更新 .env，新增配置项:", additions or "无（已存在）")
PY

echo "==> [2/4] 启动 PostgreSQL 并执行幂等增量表迁移 (scripts/migrate_v1_2.sql)..."
docker compose up -d postgres
set -a
source .env
set +a
for i in $(seq 1 20); do
  if docker exec pytravel-postgres pg_isready -U "${POSTGRES_USER:-pytravel}" -d "${POSTGRES_DB:-pytravel}" >/dev/null 2>&1; then
    break
  fi
  sleep 2
done
docker exec -i pytravel-postgres psql -U "${POSTGRES_USER:-pytravel}" -d "${POSTGRES_DB:-pytravel}" < scripts/migrate_v1_2.sql

echo "==> [3/4] 拉取 MinIO、重建后端与前端镜像并平滑重启业务容器..."
docker compose pull minio
docker compose build mock-enterprise frontend
docker compose up -d minio
docker compose up -d --force-recreate mock-enterprise tuniu-mcp oa-mcp erp-expense-mcp weather-mcp api-gateway frontend

echo "==> [4/4] 等待网关就绪并校验健康状态..."
for i in $(seq 1 30); do
  if curl -fsS http://127.0.0.1:8000/health >/dev/null 2>&1; then
    curl -fsS http://127.0.0.1:8000/health
    echo ""
    echo "升级完成！现有 PostgreSQL 与 Redis 数据已完整保留，MinIO 对象存储已上线。"
    exit 0
  fi
  sleep 2
done

echo "网关健康检查超时，请运行 docker compose logs --tail=80 api-gateway 排查。"
exit 1
