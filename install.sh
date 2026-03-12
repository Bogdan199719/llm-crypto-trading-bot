#!/usr/bin/env bash
set -euo pipefail

PROJECT_DIR="$(cd "$(dirname "${BASH_SOURCE[0]}")" && pwd)"
cd "$PROJECT_DIR"

if ! command -v docker >/dev/null 2>&1; then
  echo "[error] Docker не найден. Установите Docker Engine и повторите попытку." >&2
  exit 1
fi

if ! docker compose version >/dev/null 2>&1; then
  echo "[error] Docker Compose plugin не найден. Нужна команда 'docker compose'." >&2
  exit 1
fi

if [[ ! -f .env ]]; then
  cp .env.example .env
  echo "[info] Создан файл .env на основе .env.example"
else
  echo "[info] Используется существующий .env"
fi

random_secret() {
  python3 - <<'PY'
import secrets
print(secrets.token_urlsafe(24))
PY
}

random_long_secret() {
  python3 - <<'PY'
import secrets
print(secrets.token_urlsafe(48))
PY
}

set_env_value() {
  local key="$1"
  local value="$2"

  if grep -q "^${key}=" .env; then
    sed -i "s#^${key}=.*#${key}=${value}#" .env
  else
    echo "${key}=${value}" >> .env
  fi
}

ensure_env_value() {
  local key="$1"
  local default_value="$2"

  if ! grep -q "^${key}=" .env; then
    echo "${key}=${default_value}" >> .env
  fi
}

get_env_value() {
  local key="$1"
  grep -E "^${key}=" .env | head -n 1 | cut -d= -f2-
}

ensure_secret_if_placeholder() {
  local key="$1"
  local placeholder="$2"
  local generator="$3"

  local current_value=""
  current_value="$(get_env_value "$key" || true)"

  if [[ -z "$current_value" || "$current_value" == "$placeholder" ]]; then
    local new_value=""
    new_value="$($generator)"
    set_env_value "$key" "$new_value"
    echo "$new_value"
  fi
}

ensure_env_value "ADMIN_USERNAME" "admin"

POSTGRES_PASSWORD_VALUE="$(ensure_secret_if_placeholder "POSTGRES_PASSWORD" "changeme" random_secret || true)"
REDIS_PASSWORD_VALUE="$(ensure_secret_if_placeholder "REDIS_PASSWORD" "changeme" random_secret || true)"
ADMIN_PASSWORD_VALUE="$(ensure_secret_if_placeholder "ADMIN_PASSWORD" "change-me-before-deploy" random_secret || true)"
ADMIN_API_TOKEN_VALUE="$(ensure_secret_if_placeholder "ADMIN_API_TOKEN" "changeme-api-token-change-this" random_secret || true)"
WEB_SECRET_KEY_VALUE="$(ensure_secret_if_placeholder "WEB_SECRET_KEY" "changeme-secret-key-change-this-32c" random_long_secret || true)"

if [[ -n "${POSTGRES_PASSWORD_VALUE:-}" ]]; then
  GENERATED_POSTGRES_PASSWORD=true
fi

if [[ -n "${REDIS_PASSWORD_VALUE:-}" ]]; then
  GENERATED_REDIS_PASSWORD=true
fi

if [[ -n "${ADMIN_PASSWORD_VALUE:-}" ]]; then
  GENERATED_ADMIN_PASSWORD="$ADMIN_PASSWORD_VALUE"
fi

if [[ -n "${ADMIN_API_TOKEN_VALUE:-}" ]]; then
  GENERATED_ADMIN_API_TOKEN=true
fi

if [[ -n "${WEB_SECRET_KEY_VALUE:-}" ]]; then
  GENERATED_WEB_SECRET_KEY=true
fi

CURRENT_POSTGRES_PASSWORD="$(get_env_value "POSTGRES_PASSWORD" || true)"
CURRENT_REDIS_PASSWORD="$(get_env_value "REDIS_PASSWORD" || true)"

if [[ -z "$(get_env_value "DATABASE_URL" || true)" ]] || grep -q '^DATABASE_URL=postgresql+asyncpg://bot:changeme@postgres:5432/trading_bot$' .env; then
  set_env_value "DATABASE_URL" "postgresql+asyncpg://bot:${CURRENT_POSTGRES_PASSWORD}@postgres:5432/trading_bot"
fi

if [[ -z "$(get_env_value "REDIS_URL" || true)" ]] || grep -q '^REDIS_URL=redis://:changeme@redis:6379/0$' .env; then
  set_env_value "REDIS_URL" "redis://:${CURRENT_REDIS_PASSWORD}@redis:6379/0"
fi

echo "[info] Сборка и запуск контейнеров"
docker compose up -d --build

echo
echo "[done] Проект запущен"
echo "[done] Веб-админка: http://localhost:8000/web/login"
echo "[done] Логин указан в .env (ADMIN_USERNAME)"
if [[ -n "${GENERATED_ADMIN_PASSWORD:-}" ]]; then
  echo "[done] Сгенерирован временный ADMIN_PASSWORD: ${GENERATED_ADMIN_PASSWORD}"
  echo "[done] Рекомендуется сразу заменить его в .env"
else
  echo "[done] Пароль берётся из существующего .env"
fi
if [[ -n "${GENERATED_ADMIN_API_TOKEN:-}" || -n "${GENERATED_WEB_SECRET_KEY:-}" || -n "${GENERATED_POSTGRES_PASSWORD:-}" || -n "${GENERATED_REDIS_PASSWORD:-}" ]]; then
  echo "[done] Дополнительные локальные секреты автоматически записаны в .env"
fi
echo "[done] Swagger: http://localhost:8000/api/docs"
echo "[done] Перед LIVE-переходом проверьте BYBIT ключи и значение BYBIT_TESTNET в админке настроек."
