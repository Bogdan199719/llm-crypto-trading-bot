# Roadmap

## Цель

Довести проект до уровня, где он:
- стабильно работает в `LIVE`;
- прозрачно объясняет свои решения администратору;
- контролирует риск и расходы на LLM;
- требует в основном только поддержки и мелких исправлений.

---

## Этап 1. Stability ✅ В процессе

Приоритет: критично

- ✅ Telegram-алерты при сбоях Bybit, DeepSeek, scheduler
- ✅ Мониторинг последнего pipeline run через `last_heartbeat`
- ✅ Redis-блокировки для предотвращения параллельных pipeline runs
- ✅ Retry через tenacity для exchange API
- ✅ Автоматическое retention (очистка) `market_snapshots`/`llm_signals`/`error_logs` — ежедневно в 03:00 UTC
- ✅ Telegram уведомление при первом достижении дневных лимитов (сделки / убытки)
- ✅ Streak-info в уведомлении о закрытии сделки (серия убытков + cool-off статус)
- ✅ Автоматическая сверка позиций БД / Bybit + reconcile-path при exchange-side закрытии
- ✅ Graceful degradation для `news/macro` контекста при `HTTP 429` через cooldown вместо шумного log-spam
- ✅ Brave Search подключён как основной web-search источник для внешнего контекста
- ✅ При `429` от Brave контекст откатывается на RSS / Fed-BLS fallback вместо полного `error`
- ✅ Исправлен Telegram HTML parse bug в runtime-уведомлениях
- ⬜ Интеграционные тесты для pipeline, scheduler, Bybit, DeepSeek
- ⬜ Внешний мониторинг (Sentry / Uptime Robot / Healthchecks.io)

Критерий готовности:
- 7+ дней стабильной работы без необъяснимых сбоев;
- все ключевые ошибки обнаруживаются автоматически.

---

## Этап 2. Trading Safety ✅ Выполнено

Приоритет: критично

- ✅ Фильтр по спреду и аномальной волатильности на входе
- ✅ Явное runtime-управление плечом через `TRADING_LEVERAGE`
- ✅ Авто-определение плеча и доли депозита по quality score сигнала
- ✅ Risk-to-stop sizing вместо грубого sizing только от процента баланса
- ✅ Cool-off режим после серии стопов по символу и глобально
- ✅ Исправлена логика HTF alignment (блокировка только при ALL конфликтующих таймфреймах)
- ✅ Снижен порог MIN_CONFIDENCE до 0.60 для более активной торговли
- ✅ Настроены реалистичные лимиты для крипторынков (spread 0.35%, ATR 10%)
- ✅ LIVE risk profile: отдельные лимиты при LIVE режиме для intraday-профиля (`LIVE_MIN_CONFIDENCE=0.62`, `LIVE_MAX_OPEN_POSITIONS=3`, `LIVE_COOLDOWN_MINUTES=15`)

Критерий готовности:
- бот не переходит в агрессивный режим после просадки;
- риск контролируется даже при плохой серии сигналов.

---

## Этап 3. Strategy Quality ✅ Выполнено

Приоритет: высокий

- ✅ Multi-timeframe контекст для активного intraday-профиля `5m + 15m + 1h`
- ✅ В execution-контекст добавлены `session VWAP`, `vwap_distance_pct`, `bb_squeeze`
- ✅ Базовый market regime detection `trend / range / high_volatility`
- ✅ Scoring входов: trend, momentum, volume, ATR, spread, HTF alignment
- ✅ Исправлен LLM prompt: убран избыточный консерватизм, бот стал решительнее
- ✅ Post-trade analysis: `entry_context` (JSONB) хранит confidence, regime, ATR%, spread, HTF alignment
- ✅ Analytics API (`/api/analytics/*`): разбивка по confidence bucket, market regime, symbol, LLM quality

Критерий готовности:
- стратегия меняет поведение под тип рынка;
- есть объяснимые причины, почему сделка была открыта или отклонена.

---

## Этап 4. LLM Architecture ✅ В процессе

Приоритет: высокий

- ✅ Разделение ролей LLM: `Regime -> Entry -> Critic -> Decision Core`
- ✅ Multi-agent decision-layer теперь реально включён в runtime, а не только присутствует в коде
- ✅ Reflection memory по последним сделкам символа
- ✅ Setup score + ranking layer для отбора лучшего кандидата на слот
- ✅ Базовый внешний контекст: `NewsAPI`, RSS fallback, Fed/BLS fallback, Fear & Greed
- ✅ Дневной токен/USD-бюджет и лимиты на вторичные вызовы
- ✅ Shadow evaluation layer: альтернативные decision-профили сохраняются в БД без влияния на live-исполнение
- ✅ Диагностика `Shadow Attribution`: сравнение shadow-профилей по coverage / expectancy / avoided losers на сопоставимых закрытых сделках
- ⬜ Сохранять и сравнивать reasoning с реальным результатом сделки (feedback loop)
- ⬜ Отчёт по качеству LLM по confidence buckets (насколько 0.75+ коррелирует с прибылью)

Критерий готовности:
- LLM расходуется рационально;
- можно оценить, где ИИ реально полезен, а где нет.

---

## Этап 5. Universe Selection ✅ В процессе

Приоритет: высокий

- ✅ Базовый авто-отбор по объёму и спреду (MarketUniverseService)
- ✅ Авто-отбор теперь учитывает исполнимость под текущий депозит, плечо и запас headroom
- ✅ Ranking смещён в сторону ликвидных и движущихся пар, а не только абсолютного объёма
- ⬜ Добавить `open interest`, `funding rate` как качественные фильтры
- ⬜ Различать conservative и aggressive universe
- ⬜ Экран `Universe Selector` в админке с объяснением выбора пар
- ⬜ Исключать news-driven и pump-style инструменты

Критерий готовности:
- бот работает по качественным ликвидным инструментам, а не по случайным всплескам.

---

## Этап 6. Admin UX ✅ В процессе

Приоритет: средний

- ✅ Экран `Decision Flow` с историей сигналов и причинами блокировок
- ✅ Базовый экран аналитики по confidence / regime / symbol
- ✅ Статус синхронизации позиций БД / биржа
- ✅ Аналитика по `setup score` и его компонентам
- ✅ Простой статус перенастройки без ручной калибровки весов
- ✅ Runtime-настройки без перезапуска бота
- ✅ Обновлённый обзорный dashboard: compact status, market universe ranking, why bot did not enter
- ✅ Экран `Diagnostics`: expectancy, PF, avg win/loss, reject drivers, lost opportunities, profile matrix
- ✅ Shadow diagnostics: `Shadow Profiles` и `Shadow Attribution`
- ⬜ Экран `Universe Selector` в админке
- ⬜ Графики `equity curve`, `PnL`, `LLM cost`, `win rate by symbol`
- ⬜ Post-trade разбор: что сработало, что нет, паттерны ошибок

Критерий готовности:
- администратор понимает состояние бота без чтения логов и БД.

---

## Этап 7. Production Readiness

Приоритет: средний

- ⬜ Backup / restore БД и Redis
- ⬜ Release checklist
- ⬜ Secrets rotation policy
- ⬜ Reverse proxy + HTTPS guide (nginx config)
- ⬜ CORS_ORIGINS_RAW в .env вместо хардкода домена (✅ уже исправлено)
- ⬜ Внешняя система error tracking (Sentry)

Критерий готовности:
- проект можно безопасно передавать и сопровождать как коммерческий продукт.

---

## Ближайший практический приоритет

Текущее решение: не добавлять крупные новые механики, а дать системе поработать в `LIVE` и накопить новую серию сделок после всех последних изменений.

Актуальное состояние на 11 марта 2026:
- `LIVE`-контур работает штатно, health-check отвечает `200`
- multi-agent decision-layer реально активен в runtime
- execution-слой получил controlled uplift до `exchange min_notional`, чтобы не терять почти проходные сделки на маленьком депозите
- в live контур пережил post-deploy мониторинг без pipeline / exchange / DB ошибок
- основной текущий bottleneck сместился из инфраструктуры в торговую селективность (`setup_score`, `HOLD` rate, news-risk sensitivity)

1. **Наблюдение live-результатов**: собрать новую выборку закрытых сделок и сравнить `win rate`, `expectancy`, `profit factor`, `reject mix`
2. **Интеграционные тесты**: pipeline, scheduler, Bybit mock, DeepSeek mock
3. **Regime-aware adaptation**: проверить, в каких режимах рынок реально даёт edge, до любых новых усложнений
4. **LLM feedback loop**: сохранять reasoning и сравнивать с реальным результатом сделки
5. **Universe Selector** в админке: показывать почему выбраны именно эти пары + `open interest` / `funding rate`
6. **Equity curve / PnL графики** в дашборде
7. **Внешний мониторинг**: Sentry / Healthchecks.io для обнаружения падений
