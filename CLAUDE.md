# CLAUDE.md

This file provides guidance to Claude Code (claude.ai/code) when working with code in this repository.

## Commands

```bash
# Start (Docker — recommended)
docker compose up --build

# Start without Docker (requires local PostgreSQL + Redis)
pip install -r requirements.txt
uvicorn app.main:app --reload --host 0.0.0.0 --port 8000

# Run tests
pytest
pytest tests/test_risk_manager.py -q          # single test file

# Lint / type-check
ruff check .
mypy app/services app/api

# Syntax check
python3 -m compileall app tests

# Database migrations (auto-run at startup; manual apply)
alembic upgrade head
alembic revision --autogenerate -m "description"

# Container access
docker logs --tail 100 crypto-trading-bot-app-1    # NOT docker compose logs (stale caching bug)
docker compose exec app /bin/bash
```

**Access:** Web dashboard `http://localhost:8000/web/dashboard` · API docs `http://localhost:8000/api/docs` · Health `http://localhost:8000/api/health`

## Architecture

Single-process FastAPI app running APScheduler + Telegram bot within one asyncio event loop. All three share a PostgreSQL + Redis backend.

### Per-Symbol Trading Cycle (triggered by APScheduler)

```
ExchangeService (ccxt OHLCV fetch)
  → IndicatorService (pandas-ta: RSI/EMA/MACD/ATR)
  → SignalBuilder (builds market_snapshots DB record + snapshot dict)
  → DeepSeekService (OpenAI SDK → deepseek-chat → LLMSignal)
  → Validator (schema + confidence >= MIN_CONFIDENCE)
  → RiskManager (multi-layer gates — see below)
  → ExecutionEngine (DRY_RUN / PAPER / LIVE order placement)
  → Redis cooldown set + BotState daily counters updated
  → NotificationService (Telegram alert)
```

Order execution uses **pybit** (Bybit V5 API); market data uses **ccxt**.

### Key Modules

| Path | Purpose |
|------|---------|
| `app/main.py` | FastAPI app factory + async lifespan (service init, scheduler start, Telegram polling) |
| `app/config.py` | `Settings` class (pydantic); validates and masks secrets |
| `app/pipeline/trading_pipeline.py` | `run_for_symbol()`, `check_sl_tp()`, `heartbeat()`, `daily_reset()`, `db_cleanup()` |
| `app/scheduler/job_scheduler.py` | APScheduler setup; staggered trading jobs + system jobs (10 total) |
| `app/services/risk_manager.py` | All trading gates (see Risk Management below) + LIVE risk profile |
| `app/services/deepseek_service.py` | OpenAI-compatible client → `https://api.deepseek.com` |
| `app/services/runtime_settings.py` | Reads `settings_overrides` table; lets config change without restart |
| `app/models/bot_state.py` | Singleton (id=1): mode, paused, safe_mode, daily counters |
| `app/api/endpoints/analytics.py` | 5 analytics endpoints (Bearer token required): trades, by-confidence, by-regime, by-symbol, llm-quality |
| `app/services/multi_agent_decision_service.py` | Optional multi-agent pipeline: Regime Agent → Entry Agent → Risk Critic → Decision Core; falls back to single-agent on failure |
| `app/services/shadow_evaluation_service.py` | Re-evaluates each signal against Conservative/Baseline/Balanced/Aggressive profiles; results in `shadow_decisions` table |
| `app/services/market_context_service.py` | Bybit derivatives API: open interest, funding rate, taker flow, orderbook imbalance, mark/index/basis |
| `app/services/news_macro_context_service.py` | Brave Search + NewsAPI + RSS fallback + Fear & Greed; degrades gracefully on 429 |
| `app/services/market_universe_service.py` | Auto-pair selection: whitelist, volume/spread filters, performance-aware ranking |
| `app/services/reflection_memory_service.py` | Per-symbol recent-trade memory (side-aware) to detect and suppress repeated-loss bias |
| `app/services/position_review_service.py` | Periodic LLM review of open positions; actions: HOLD / MOVE_STOP / REDUCE / CLOSE |
| `app/services/position_sync_service.py` | Heartbeat reconciliation between DB positions and live Bybit state |

### Indicators

`IndicatorService` computes via pandas-ta: RSI(14), EMA(9/21/50), MACD(12/26/9), ATR(14), Bollinger Bands(20, 2σ), Stochastic RSI(14,14,3,3). Column names: `BBU_20_2.0_2.0`, `STOCHRSIk_14_14_3_3` (verify with pandas-ta docs if adding new indicators).

### Risk Management Layers (in order)

1. Pause / Safe Mode check
2. LIVE stricter overrides applied (`_effective_limits()`) — LIVE mode uses `LIVE_*` config
3. Confidence threshold (LIVE: 0.65, DRY_RUN: 0.60)
4. Daily loss limit (`MAX_DAILY_LOSS_PCT`)
5. Max trades per day (`MAX_TRADES_PER_DAY`)
6. Per-symbol Redis cooldown (`COOLDOWN_MINUTES`)
7. Max open positions (LIVE: 2, DRY_RUN: 3)
8. Minimum balance (`MIN_BALANCE_USDT = 50`)
9. Symbol whitelist
10. Trend alignment (EMA: blocks BUY on strong_downtrend, SELL on strong_uptrend)
11. RSI extreme filter
12. Spread filter (`MAX_ENTRY_SPREAD_PCT = 0.35%`)
13. HTF alignment (blocks only when ALL higher timeframes conflict)
14. ATR volatility filter (`MAX_ENTRY_ATR_PCT = 10%`)
15. Losing streak cool-off (symbol-level and global, via Redis)

After approval: exchange minimum lot size check + quantity rounding via `ExchangeService.get_symbol_lot_info()`. Skips trade (not error) if qty < min_qty after rounding.

The LLM is **analytical only** — RiskManager is the mandatory gate.

### LIVE Mode

- Bot mode stored in `bot_state.mode` (not `.env`) — persists across restarts
- LIVE mode applies stricter limits: `LIVE_MIN_CONFIDENCE=0.65`, `LIVE_MAX_POSITION_SIZE_PCT=0.03`, `LIVE_MAX_OPEN_POSITIONS=2`, `LIVE_COOLDOWN_MINUTES=30`
- Position sizing: `MAX_RISK_PER_TRADE_PCT=0.007` (0.7% of balance per trade in LIVE)
- DeepSeek historically returns confidence 0.55–0.72; `LIVE_MIN_CONFIDENCE=0.65` is calibrated to this range

### Runtime Configuration

`settings_overrides` table allows tuning parameters without restart. The web dashboard (`/web/settings`) and REST API (`POST /api/config`) both write to this table. APScheduler reloads jobs automatically if trading pairs or interval changes.

### Database Schema (key tables)

`bot_state` → `market_snapshots` → `llm_signals` → `trade_decisions` → `orders` → `trades` / `positions`

Logging tables: `alerts`, `error_logs`, `system_events`. `trades.entry_context` JSONB stores: confidence, trend, market_regime, atr_pct, spread_pct.

Migrations in `alembic/versions/`: `0001_initial_schema`, `0002_add_entry_context`, `0003_add_shadow_decisions`, `0004_add_trade_partial_exit_fields`, `0005_add_position_review_events`, `0006_add_trade_feedback`.

### Observability

- Use `docker logs --tail 100 crypto-trading-bot-app-1` (NOT `docker compose logs`) to avoid stale caching
- Pipeline fires every 5 min per symbol; first fire at `start_date` = 30s + 20s×i after scheduler start
- `LLM_ONLY_ON_NEW_CANDLE=true` — skips pipeline if current 15m candle already processed (no new snapshot created = normal, not an error)
- DB is ground truth: check `last_pipeline_run` in `bot_state` to verify pipeline is running

## Root Causes of Negative Win Rate (fixed March 2026)

- **Forced BUY bias in multi-agent**: `_bootstrap_entry_from_regime` + `_regime_entry_fusion` in `multi_agent_decision_service.py` converted HOLD→BUY whenever regime said "bullish" — both disabled
- **`_aligned_with_regime` too loose**: counted "neutral" as aligned for BUY — changed to require strictly "bullish"/"bearish"
- **HTF "ranging" inflated setup_score**: `_compute_quality_score` and `_trade_profile` counted ranging HTF as aligned for BUY — changed to only count `strong_uptrend`/`strong_downtrend`
- **`daily_loss_usd` never updated**: `check_sl_tp()` didn't increment `bot_state.daily_loss_usd` on SL hits — fixed in `trading_pipeline.py`
- **EXCHANGE_SYNC_CLOSED skipped streak counter**: `reconcile_missing_exchange_position()` missing `record_trade_close()` — fixed in `position_manager.py`
- **ATR_STOP_MULTIPLIER=1.5**: produced stops of 0.27–0.75% from entry, within crypto noise band — raised to 2.0 via `settings_overrides`
- **ATR_TP_MULTIPLIER=3.0**: raised to 4.0 to maintain 2:1 R:R with wider stops
- **SHORT_SETUP_SCORE_PREMIUM=0.04**: penalized SELL signals, reinforcing bullish bias — set to 0.0

## Coding Style

- 4-space indentation, `snake_case` modules/functions/vars, `PascalCase` classes, `UPPER_SNAKE_CASE` env vars
- No linter config committed — match existing codebase style
- Tests use pytest + pytest-asyncio + pytest-mock; mock exchange/Redis/cooldowns, never hit live services
- Add tests for changes to risk logic, indicators, API behavior, or config parsing

## Environment

Copy `.env.example` to `.env`. Development defaults: `TRADING_MODE=DRY_RUN`, `BYBIT_TESTNET=true`. Sensitive vars: `BYBIT_API_KEY/SECRET`, `DEEPSEEK_API_KEY`, `ADMIN_API_TOKEN`, `WEB_SECRET_KEY`, `DATABASE_URL`, `REDIS_URL`.
