#!/usr/bin/env bash
set -euo pipefail

PROJECT_DIR="$(cd "$(dirname "${BASH_SOURCE[0]}")/.." && pwd)"
cd "$PROJECT_DIR"

echo "[info] Проверка репозитория перед публикацией"

SENSITIVE_FILES="$(find . -maxdepth 2 -type f \( -name ".env" -o -name ".env.local" -o -name "*.pem" -o -name "*.key" -o -name "*.crt" -o -name "*.p12" -o -name "*.pfx" -o -name "*.sql" -o -name "*.sqlite" -o -name "*.sqlite3" -o -name "*.db" \) | sort || true)"

if [[ -n "$SENSITIVE_FILES" ]]; then
  echo "[info] Найдены локальные чувствительные файлы. Проверяю, что Git их игнорирует"

  while IFS= read -r file; do
    [[ -z "$file" ]] && continue

    if command -v git >/dev/null 2>&1 && [[ -d .git ]]; then
      if git check-ignore -q "$file"; then
        continue
      fi

      echo "[error] Файл не игнорируется Git и может попасть в push: $file" >&2
      exit 1
    fi

    echo "[warn] Git не инициализирован или недоступен. Убедитесь вручную, что файл не будет добавлен: $file"
  done <<< "$SENSITIVE_FILES"
fi

SECRET_HITS="$(rg -n --hidden \
  --glob '!.env' \
  --glob '!.env.*' \
  --glob '!README.md' \
  --glob '!docs/**' \
  --glob '!.gitignore' \
  --glob '!tests/**' \
  --glob '!__pycache__/**' \
  --glob '!.mypy_cache/**' \
  --glob '!.pytest_cache/**' \
  --glob '!.ruff_cache/**' \
  '(AKIA[0-9A-Z]{16}|AIza[0-9A-Za-z_-]{35}|ghp_[A-Za-z0-9]{36,}|github_pat_[A-Za-z0-9_]{20,}|sk-[A-Za-z0-9_-]{20,}|-----BEGIN (RSA|EC|OPENSSH|DSA|PGP) PRIVATE KEY-----)' \
  . || true)"

if [[ -n "$SECRET_HITS" ]]; then
  echo "[error] Найдены подозрительные секреты в репозитории:" >&2
  echo "$SECRET_HITS" >&2
  exit 1
fi

echo "[ok] Явных секретов вне шаблонов и документации не найдено"
echo "[ok] Перед git add проверьте, что в индекс не попали .env, дампы и локальные ключи"
