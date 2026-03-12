# Architecture

## Component Diagram

```
┌────────────────────────────────────────────────────────────────┐
│                        Docker Compose                          │
│                                                                │
│  ┌─────────────────────────────────────────────────────────┐   │
│  │                    app (FastAPI)                        │   │
│  │                                                         │   │
│  │  ┌──────────────┐  ┌──────────────┐  ┌──────────────┐  │   │
│  │  │  REST API     │  │ Web Dashboard│  │  Telegram    │  │   │
│  │  │  /api/*       │  │  /web/*      │  │  Polling     │  │   │
│  │  └──────────────┘  └──────────────┘  └──────────────┘  │   │
│  │                                                         │   │
│  │  ┌─────────────────────────────────────────────────┐    │   │
│  │  │                APScheduler                      │    │   │
│  │  │  • Trading jobs (1 per symbol, every N min)     │    │   │
│  │  │  • SL/TP monitor (every 60s)                   │    │   │
│  │  │  • Heartbeat (every 5min)                      │    │   │
│  │  │  • Daily reset (midnight UTC)                  │    │   │
│  │  └─────────────────────────────────────────────────┘    │   │
│  │                                                         │   │
│  │  ┌─────────────────────────────────────────────────┐    │   │
│  │  │              Trading Pipeline                   │    │   │
│  │  │                                                  │    │   │
│  │  │  ExchangeService → IndicatorService              │    │   │
│  │  │  → SignalBuilder → DeepSeekService               │    │   │
│  │  │  → Validator → RiskManager → ExecutionEngine    │    │   │
│  │  └─────────────────────────────────────────────────┘    │   │
│  └─────────────────────────────────────────────────────────┘   │
│                                                                │
│  ┌───────────────┐  ┌───────────────┐                          │
│  │  PostgreSQL   │  │    Redis      │                          │
│  │  (all data)   │  │  (cooldowns)  │                          │
│  └───────────────┘  └───────────────┘                          │
└────────────────────────────────────────────────────────────────┘
```

## Data Flow

```
1. APScheduler triggers run_for_symbol("BTCUSDT")

2. ExchangeService
   ├── fetch_ohlcv("BTCUSDT", "5m", limit=100)  [base timeframe]
   ├── fetch_ohlcv("BTCUSDT", "15m"/"1h", limit=100) [HTF context]
   └── fetch_ticker("BTCUSDT")                    [ccxt, sync in executor]

3. IndicatorService.calculate(ohlcv_df, settings)
   └── pandas-ta: RSI(14), EMA(9,21,50), MACD(12,26,9), ATR(14), VWAP distance, Bollinger squeeze, volume_change, volume_vs_avg, atr_pct

4. SignalBuilder.build_snapshot(...)
   └── Dict with price, OHLCV, base indicators, session VWAP context, higher timeframe context, derivatives, news/macro and portfolio state

5. DB: INSERT market_snapshots

6. MultiAgentDecisionService.analyze(snapshot)
   ├── Regime → Entry → Critic → Decision Core
   ├── If multi-agent returns weak HOLD without a hard critic block, pipeline can request a single-agent second opinion
   └── Returns: {direction, confidence, reasoning, key_factors}

6a. DeepSeek JSON recovery
The runtime first tries to salvage lightly malformed JSON locally when the
schema is still obvious, then retries the model, and only after that uses a
dedicated repair prompt. This lowers cost and reduces noisy HOLDs caused only
by formatting glitches.

7. Validator.validate(llm_result)
   ├── Check direction in {BUY, SELL, HOLD}
   ├── Check confidence 0.0–1.0
   ├── Check reasoning non-empty
   └── If confidence < MIN_CONFIDENCE → auto-downgrade to HOLD

8. DB: INSERT llm_signals

9. RiskManager.evaluate(signal, bot_state, positions, balance)
   ├── Check: not_paused
   ├── Check: not safe_mode
   ├── Check: direction != HOLD
   ├── Check: daily_trade_count < MAX_TRADES_PER_DAY
   ├── Check: daily_loss_usd < balance * MAX_DAILY_LOSS_PCT
   ├── Check: open_positions < MAX_OPEN_POSITIONS
   ├── Check: no existing open position in the same symbol (no pyramiding)
   ├── Check: balance >= MIN_BALANCE_USDT
   ├── Check: symbol in whitelist
   ├── Check: cooldown elapsed (Redis TTL)
   ├── Check: signal aligned with strong EMA trend
   ├── Check: RSI extreme does not contradict direction
   ├── Check: spread at entry below threshold
   ├── Check: ATR% below volatility threshold
   └── Compute: SL/TP (ATR + swing-structure aware), leverage, margin allocation, risk-to-stop position_size

10. DB: INSERT trade_decisions

11. PositionManager / exchange protection
   ├── SL/TP pushed to exchange in LIVE mode
   ├── if exchange protection cannot be armed right after fill, the system immediately sends a reduce-only emergency close instead of leaving an unprotected live position open
   ├── per-position processing errors are isolated, so one failing symbol does not stop monitoring for the rest of the portfolio
   └── Stop can move to break-even after ~1R move in favor, or use a stronger `trend_runner` ratchet for A+ trend setups

12. ExecutionEngine.execute(decision, mode)
    ├── DRY_RUN: instant simulated fill
    ├── PAPER:   simulated fill + fee
    └── LIVE:    set leverage (if needed) + pybit.place_order() on Bybit

13. DB: INSERT orders + trades + positions

14. Redis: SET cooldown:BTCUSDT TTL
15. Redis: update losing streak counters + optional symbol/global cool-off TTL

16. bot_state.daily_trade_count += 1

17. DB: COMMIT everything

18. NotificationService → Telegram
```

## Database Entity Relationships

```
market_snapshots
    └── llm_signals (snapshot_id FK)
            └── shadow_decisions (signal_id FK, snapshot_id FK)
            └── trade_decisions (signal_id FK)
                    └── orders (decision_id FK)
                            ├── trades.entry_order_id FK
                            └── trades.exit_order_id FK (nullable)
                                    └── positions (trade_id FK)

Standalone:
    alerts
    error_logs
    system_events
    settings_overrides
    bot_state (singleton id=1)
```

## Key Design Decisions

### 1. LLM as analytical module only
DeepSeek receives only market data and returns analytical outputs.
It cannot directly trigger trades. The RiskManager is a mandatory gate.

### 1a. Multi-agent is enabled in runtime
The live application now actually wires `MultiAgentDecisionService` on startup.
This matters because the project architecture already relied on:
- `Regime`
- `Entry`
- `Critic`
- `Decision Core`

Before this fix the code path existed but the service was not instantiated at runtime.
Now docs and runtime match.

### 2. All risk in one place
RiskManager contains ALL capital protection logic. This makes it easy to audit,
test independently, and modify without touching the pipeline.

### 3. Structure-aware SL/TP
Stop loss and take profit are computed outside the LLM. The bot starts with ATR
as the volatility baseline, then widens the stop if recent swing structure
demands more room. This reduces noise stop-outs on trend-following entries.

### 4. BotState as DB singleton
Global state (pause, safe mode, daily counters) is in Postgres row id=1.
This means state survives container restarts. The pipeline reads fresh state
at the start of each run to avoid stale data. On startup, the persisted mode is
also synchronized with the configured runtime mode so admin UI, scheduler and
notifications all work from the same effective state.

### 5. Redis for cooldowns
Cooldown timers use Redis TTL — they naturally expire without cleanup jobs.
If Redis goes down, cooldowns reset (safer: may miss a trade, won't over-trade).

### 5a. Exchange position sync degrades carefully
Bybit position snapshots can occasionally come back empty. Before treating that
as a sync failure, the runtime now re-probes only the symbols that are actually
open in the local DB. This keeps monitoring conservative while cutting false
alerts from broad exchange snapshots.

### 6. Single-process design
FastAPI + APScheduler + Telegram all run in one asyncio event loop.
This is correct for MVP load (2-3 pairs, 5-minute interval).
Scale-out path: extract scheduler to a separate Celery worker.

### 7. LLM budget guard
The project now tracks prompt/completion usage in Postgres and can block new LLM
calls once a daily token or USD budget is exhausted. This prevents silent cost
drift during high-frequency or multi-agent runs.

### 8. Shadow evaluation layer
Each live signal can now be re-evaluated against alternative decision profiles
(`Conservative`, `Baseline`, `Balanced`, `Aggressive`) without affecting
execution. These shadow rows are stored in Postgres and later used by the
diagnostics page to compare coverage, expectancy and avoided losers on
comparable closed trades.

### 9. External context degradation
News and macro context are optional. The runtime now prefers `Brave Search API`
for fresh crypto and macro search, but if an external provider returns rate-limit
errors such as HTTP 429, the service enters a cooldown window and degrades
gracefully instead of spamming logs or blocking the live trading loop.

Fallback chain:
- Brave Search → RSS for crypto news
- Brave / TradingEconomics → Fed/BLS RSS + Fear & Greed for macro
