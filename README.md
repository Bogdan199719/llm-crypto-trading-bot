# LLM Crypto Trading Bot

AI-бот для торговли на Bybit с FastAPI, Telegram-управлением, веб-админкой, PostgreSQL и Redis. Репозиторий подготовлен для публичного клонирования: реальные ключи не хранятся в Git, локальные секреты создаются в `.env`, а запуск можно выполнить одной командой через `./install.sh`.

## Что умеет проект

- торгует в режимах `DRY_RUN`, `PAPER` и `LIVE`;
- работает с Bybit, Telegram и веб-админкой из одного контура;
- использует LLM-контур принятия решений с risk-layer и review-агентом по открытым позициям;
- показывает аналитику, диагностику, decision flow и состояние открытых сделок;
- поддерживает runtime-настройки без правки Python-кода;
- запускается локально через Docker Compose и подходит для самостоятельного развёртывания.

## Запуск за 5 минут

```bash
git clone https://github.com/Bogdan199719/llm-crypto-trading-bot.git
cd llm-crypto-trading-bot
./install.sh
```

`install.sh`:

- создаст локальный `.env` из `.env.example`;
- автоматически сгенерирует `POSTGRES_PASSWORD`, `REDIS_PASSWORD`, `ADMIN_PASSWORD`, `ADMIN_API_TOKEN` и `WEB_SECRET_KEY`, если в шаблоне стоят placeholder-значения;
- соберёт и поднимет контейнеры через `docker compose`.

После этого обычно нужно заполнить только внешние ключи в локальном `.env`:

- `BYBIT_API_KEY`
- `BYBIT_API_SECRET`
- `DEEPSEEK_API_KEY`
- `TELEGRAM_BOT_TOKEN`
- `TELEGRAM_ADMIN_IDS_RAW`

## Почему репозиторий безопасно клонировать

- `.env` и локальные секреты исключены через `.gitignore`;
- в репозитории хранится только `.env.example` с шаблонными значениями;
- перед публикацией можно выполнить `./scripts/prepublish_check.sh`;
- для локального запуска не нужно вручную создавать пароли базы, Redis и web-сессии.

## Ключевые возможности

- веб-админка на русском языке с логином и паролем;
- decision flow с разбором reasoning, risk-checks и setup score;
- analytics и diagnostics по закрытым сделкам, shadow-профилям и review-действиям;
- авто-отбор ликвидных Bybit USDT perpetual пар;
- `news + macro` контекст с fallback при ошибках внешних API;
- adaptive position review: `HOLD`, `MOVE_STOP`, `REDUCE`, `CLOSE`.

## Текущее состояние

На текущем этапе проект доведён до рабочего `LIVE`-контура:

- scheduler, pipeline, Telegram и веб-админка работают согласованно;
- бот открывает реальные сделки на Bybit и ведёт их через risk/execution pipeline;
- после последних правок live-контур уже доводит часть сетапов до `risk_approved`, и как минимум одна реальная позиция по `NEARUSDT` была открыта в `LIVE`;
- exchange/DB sync контролируется автоматически и виден через `/api/positions-sync`;
- `Decision Flow` показывает multi-agent reasoning, risk-checks, setup score, derivatives context и внешний `news/macro` контекст;
- аналитика показывает качество сигналов, buckets по `setup score` и простой статус перенастройки без сложных ручных действий.
- diagnostics теперь показывает не только approval rate shadow-профилей, но и какой из них выглядит сильнее по фактическим закрытым сделкам.
- diagnostics теперь показывает и контур сопровождения открытых сделок: какие management styles реально применяются, какой стиль даёт лучший `avg closed PnL` и какие review-действия чаще всего исполняются.
- `news/macro` контекст теперь деградирует аккуратно: при `HTTP 429` внешний источник уходит в cooldown и не мешает live-торговле.
- после рестарта бот больше не ждёт полного интервала планировщика: `bootstrap`-задачи запускают первые trading cycles почти сразу.
- auto-universe теперь учитывает не только ликвидность и исполнимость, но и фактическую результативность символов по закрытым сделкам, чтобы слабые пары автоматически теряли приоритет.

Дальше проект оставляется в режиме наблюдения на несколько дней:

- не планируются большие рефакторинги без накопления новых live-данных;
- цель ближайшего окна наблюдения — собрать больше закрытых сделок и оценить качество решений на реальном рынке;
- отдельное внимание нужно смотреть на `win rate`, `expectancy`, `profit factor`, mix причин отклонений и поведение shadow-профилей;
- следующие изменения должны опираться уже на фактическую статистику, а не на гипотезы.

## Стек

- FastAPI
- SQLAlchemy Async + Alembic
- PostgreSQL
- Redis
- APScheduler
- python-telegram-bot
- ccxt + pybit
- DeepSeek API

## Быстрый старт

### Вариант 1. Установка одной командой после `git clone`

```bash
cd crypto-trading-bot
./install.sh
```

Скрипт:
- создаст `.env`, если его нет;
- автоматически сгенерирует локальные секреты для `POSTGRES_PASSWORD`, `REDIS_PASSWORD`, `ADMIN_PASSWORD`, `ADMIN_API_TOKEN` и `WEB_SECRET_KEY`, если в `.env` стоят placeholder-значения;
- соберёт и поднимет контейнеры через `docker compose`.

### Вариант 2. Ручной запуск

```bash
cp .env.example .env
nano .env
docker compose up --build
```

После первого запуска обычно достаточно заполнить только внешние ключи:

- `BYBIT_API_KEY`
- `BYBIT_API_SECRET`
- `DEEPSEEK_API_KEY`
- `TELEGRAM_BOT_TOKEN`
- `TELEGRAM_ADMIN_IDS_RAW`

## URL после запуска

- Веб-админка: `http://localhost:8000/web/login`
- Swagger: `http://localhost:8000/api/docs`
- Health: `http://localhost:8000/api/health`

## Доступ в веб-админку

Учётные данные задаются в `.env`:

```bash
ADMIN_USERNAME=admin
ADMIN_PASSWORD=your-strong-password
```

Важно: `ADMIN_API_TOKEN` нужен только для REST API, а не для входа в веб-интерфейс.

## Безопасная публикация на GitHub

Для публичного репозитория коммитьте только код, шаблоны и документацию. Реальные секреты должны жить только в локальном `.env`, который уже исключён через `.gitignore`.

Перед первым `git push` выполните:

```bash
./scripts/prepublish_check.sh
```

Что важно:

- в GitHub не должны попадать `.env`, дампы БД, локальные `.db/.sqlite`, сертификаты и приватные ключи;
- публикуйте только `.env.example` с пустыми или шаблонными значениями;
- если реальный ключ уже когда-либо попадал в коммит, его нужно считать скомпрометированным и сразу перевыпустить;
- перед публикацией проверьте индекс командой `git status`, чтобы случайно не добавить локальные секреты.

## Где что находится

- `app/api/` — REST API
- `app/web/` и `app/templates/` — веб-админка
- `app/telegram/` — Telegram-бот
- `app/services/` — биржа, индикаторы, риск, исполнение, runtime-настройки
- `app/pipeline/` — торговый конвейер
- `app/scheduler/` — планировщик задач
- `tests/` — тесты
- `docs/` — документация

## Управление режимами

### Через Telegram

- `/status` — сводка и кнопки управления
- `/enable_live` — переключить в `LIVE`
- `/disable_live` — вернуть безопасный режим `Демо`
- `/pause` / `/resume`
- `/safe_mode`

### Через веб-админку

- страница обзора: `/web/dashboard`
- экран цепочки решений: `/web/dashboard/decision-flow`
- аналитика стратегии: `/web/dashboard/analytics`
- диагностика стратегии: `/web/dashboard/diagnostics`
- страница runtime-настроек: `/web/dashboard/settings`

Если включён тестовый контур `BYBIT_TESTNET=true`, переход в `LIVE` будет заблокирован.

## Runtime-настройки

Из админки можно менять:
- торговые пары;
- автоподбор торговых пар;
- интервал запуска;
- параметры риска;
- отдельный `LIVE` risk profile;
- quality-фильтры входа по спреду и волатильности;
- риск на сделку `MAX_RISK_PER_TRADE_PCT`;
- целевое плечо `TRADING_LEVERAGE`;
- лимиты дневного LLM-бюджета;
- параметры индикаторов;
- список старших таймфреймов для анализа.
- `BYBIT_TESTNET`.
- `BRAVE_SEARCH_API_KEY` для внешнего web-search контекста новостей и макро.

Изменения сохраняются в таблицу `settings_overrides` и применяются без правки исходников. При изменении пар или интервала APScheduler автоматически пересобирает торговые задачи.

### Текущие production overrides

На текущем прод-контуре уже применён более частый intraday-профиль:

- `CANDLE_TIMEFRAME=5m`
- `HTF_TIMEFRAMES_RAW=15m,1h`
- `AUTO_PAIR_COUNT=12`
- `AUTO_PAIR_MIN_VOLUME_USD=25000000`
- `AUTO_PAIR_MAX_SPREAD_PCT=0.20`
- `MAX_TRADES_PER_DAY=30`
- `COOLDOWN_MINUTES=10`
- `MIN_CONFIDENCE=0.58`
- `MIN_SETUP_SCORE=0.56`
- `HIGH_SELECTIVITY_MIN_SETUP_SCORE=0.62`
- `MAX_DYNAMIC_LEVERAGE=4.0`
- `MAX_ENTRY_SPREAD_PCT=0.25`
- `MAX_ENTRY_ATR_PCT=7.5`
- `MIN_ADX=16`
- `MIN_EMA_STACK_SPREAD_PCT=0.15`
- `MIN_BODY_TO_RANGE_RATIO=0.30`
- `MAX_OPPOSITE_WICK_RATIO=0.50`
- `MIN_CLOSE_LOCATION_LONG=0.52`
- `MAX_CLOSE_LOCATION_SHORT=0.48`
- `CHASE_ENTRY_ATR_FRACTION=0.45`
- `CHASE_ENTRY_BB_PCT=0.92`
- `CHASE_ENTRY_STOCH_THRESHOLD=90`
- `TREND_RUNNER_MIN_SETUP_SCORE=0.74`
- `LIVE_MIN_CONFIDENCE=0.62`
- `LIVE_MIN_SETUP_SCORE=0.58`
- `LIVE_HIGH_SELECTIVITY_MIN_SETUP_SCORE=0.64`
- `LIVE_COOLDOWN_MINUTES=15`
- `LIVE_MAX_OPEN_POSITIONS=3`
- `LIVE_MAX_RISK_PER_TRADE_PCT=0.0055`

Эти значения уже записаны в `settings_overrides` и переживают рестарт контейнера.

## Авто-отбор пар

Если `AUTO_PAIR_SELECTION=true`, бот:
- берёт только `USDT` perpetual контракты Bybit;
- исключает пары с низкой ликвидностью и широким спредом;
- отбирает пары только из белого списка крупных монет `AUTO_PAIR_ALLOWLIST_RAW`;
- проверяет, исполнима ли пара при текущем балансе, risk-лимитах и допустимом плече;
- ранжирует их по ликвидности, волатильности и запасу исполнимости под текущий депозит;
- добавляет performance-aware поправку по фактическим закрытым сделкам: устойчиво слабые символы получают штраф, сильные символы получают бонус;
- автоматически держит более компактный universe на маленьком депозите и расширяет его по мере роста баланса;
- записывает выбранные пары в runtime `TRADING_PAIRS_RAW`.

Текущая логика нужна, чтобы бот не лез в случайные low-cap и хайповые инструменты только из-за краткосрочного всплеска объёма.

## Экономия LLM

Чтобы не сжигать лишние токены:
- `DEEPSEEK_MAX_TOKENS` снижен до разумного уровня для короткого JSON-ответа;
- prompt сделан компактнее;
- при `LLM_ONLY_ON_NEW_CANDLE=true` модель не вызывается повторно на той же свече.
- в dashboard считаются prompt/completion tokens и примерный USD cost;
- можно задать `LLM_MAX_DAILY_COST_USD` и `LLM_MAX_DAILY_TOKENS`, чтобы новые LLM-вызовы останавливались после достижения лимита.

## Новая архитектура принятия решения

Текущий контур развивается в сторону `LLM as trader brain`, а не rule-based бота:

- `Regime Agent` оценивает состояние рынка на старших ТФ;
- `Entry Agent` ищет точку входа на младшем ТФ;
- `Risk Critic` отбраковывает поздние, перегретые и crowd-heavy входы;
- `Decision Core` собирает финальный сигнал;
- `Reflection Memory` подмешивает контекст последних сделок по символу;
- при уже открытой позиции по символу отдельный `Position Review Agent` получает state позиции и решает, держать её, подтягивать стоп, сокращать объём или закрывать сделку досрочно;
- review-агент сам выбирает стиль сопровождения `AGGRESSIVE / BALANCED / CONSERVATIVE`, а `PositionManager` применяет разные пороги для `MOVE_STOP`, `REDUCE` и `CLOSE`;
- пирамидинг в тот же символ заблокирован риск-движком;
- при сбое нового слоя система откатывается на старый single-agent анализ без остановки торговли.

Дополнительный контекст берётся из Bybit derivatives API:
- open interest;
- funding;
- buy/sell ratio;
- premium index.
- orderbook imbalance;
- recent taker trade flow;
- mark / index / last price;
- basis и premium-vs-mark.

Дополнительный внешний контекст:
- `Brave Search API` для web-search по свежим crypto-событиям и макро-триггерам;
- `NewsAPI` для crypto-news по символу;
- fallback без ключей через RSS-источники;
- макро-контекст через `Fed/BLS` fallback;
- `Fear & Greed` через public API `alternative.me`.

Если `Brave Search` или другой внешний источник отвечает `429 Too Many Requests`, бот не останавливается:
- news-контекст откатывается на RSS;
- macro-контекст откатывается на `Fed/BLS + Fear & Greed`;
- live-контур продолжает работу без блокировки пайплайна.

Пользовательский интерфейс не делает второй запрос в LLM для перевода. Бот просит модель сразу возвращать `reasoning` и `key_factors` на русском, а для старых записей в истории применяет локальную нормализацию отображения без дополнительных API-расходов.

## Эксплуатация сервера

На целевом сервере применены базовые эксплуатационные настройки:
- `systemd` unit `crypto-trading-bot.service` для автоподнятия стека после перезагрузки;
- `ufw` с открытыми только `22/tcp`, `80/tcp`, `443/tcp`;
- `fail2ban` для `sshd`;
- swap-файл `2G` и мягкие `sysctl` для стабильности под пиковую нагрузку;
- лимиты docker-логов через `json-file` (`10m x 5`) для всех контейнеров.

Это означает, что backend по-прежнему доступен только через `127.0.0.1`, а внешний доступ идёт через `nginx`.

Это не ухудшает качество принятия решений, потому что ответ модели по схеме очень короткий, а на практике completion сейчас укладывается примерно в `70-90` токенов.

## API

Для `/api/control/*` нужен заголовок:

```bash
Authorization: Bearer <ADMIN_API_TOKEN>
```

Примеры:

```bash
curl http://localhost:8000/api/health
curl -H "Authorization: Bearer TOKEN" http://localhost:8000/api/status
curl -H "Authorization: Bearer TOKEN" http://localhost:8000/api/scheduler
curl -H "Authorization: Bearer TOKEN" http://localhost:8000/api/positions-sync
curl -X POST -H "Authorization: Bearer TOKEN" http://localhost:8000/api/control/pause
```

## Проверка изменений

Синтаксис проекта можно проверить так:

```bash
python3 -m compileall app tests
```

Линтинг:

```bash
ruff check .
```

Проверка типов для ключевых модулей:

```bash
mypy app/services app/api
```

Если в окружении установлен `pytest`:

```bash
python3 -m pytest -q tests
```

## Безопасность

- не храните реальные ключи Bybit, `ADMIN_PASSWORD`, `ADMIN_API_TOKEN` и `.env` в публичном репозитории;
- `.gitignore` уже исключает `.env`, но перед публикацией убедитесь, что файл не был добавлен в индекс раньше;
- перед `LIVE` обязательно проверьте `BYBIT_TESTNET=false`, лимиты риска и реальный баланс;
- рекомендуется длительно прогнать бота в режиме `Демо`, затем в `Тестнет`, и только потом включать `LIVE`.
