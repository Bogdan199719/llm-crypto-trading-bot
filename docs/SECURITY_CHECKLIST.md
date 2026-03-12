# Security Checklist

## Перед передачей клиенту

- Убедиться, что `.env` не публикуется и не отправляется в Git.
- Проверить, что `ADMIN_PASSWORD`, `ADMIN_API_TOKEN` и `WEB_SECRET_KEY` уникальны для конкретного клиента.
- Проверить, что `BYBIT_TESTNET=true`, если клиент ещё не готов к реальной торговле.
- Проверить, что `FORWARDED_ALLOW_IPS` ограничен доверенным reverse proxy.
- Проверить, что Telegram bot token выдан только для этого проекта.
- Проверить список `TELEGRAM_ADMIN_IDS_RAW`.

## Перед включением LIVE

- Задать `BYBIT_TESTNET=false`.
- Проверить Bybit API key permissions: только нужные права.
- Проверить риск-лимиты в `/web/dashboard/settings`.
- Проверить логин в админку и bearer-auth в API.
- Проверить последние ошибки в `/web/dashboard/errors`.
- Проверить `/health`, `/balance` и `/status` в Telegram.

## После публикации на GitHub

- Убедиться, что в репозитории нет `.env`, экспортов переменных и токенов в документации.
- Включить branch protection и secret scanning, если репозиторий поддерживает это.
- Если секреты когда-либо были показаны в истории, ротировать их ещё раз после публикации.
