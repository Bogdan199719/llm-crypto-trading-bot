# Trading Logic

## Indicator Interpretation

### Multi-Timeframe Context
The system now analyzes the base timeframe together with higher timeframes
(default: `15m` and `1h`, with `5m` as the entry timeframe in the active intraday profile).

Higher timeframes are used in two places:
- DeepSeek receives HTF trend and momentum context in the snapshot
- RiskManager blocks entries that directly conflict with a strong HTF trend

### RSI (Relative Strength Index, period 14)
- RSI > 70: Overbought — system labels this zone, LLM considers it
- RSI < 30: Oversold — system labels this zone, LLM considers it
- RSI 40–60: Neutral zone

### EMA Alignment (9, 21, 50 periods)
The system computes a "trend" label based on EMA ordering:
- `EMA9 > EMA21 > EMA50`: Strong uptrend
- `EMA9 < EMA21 < EMA50`: Strong downtrend
- Mixed: Ranging or potential reversal

### MACD (12, 26, 9)
- Histogram crossing above zero: Bullish momentum shift
- Histogram crossing below zero: Bearish momentum shift
- Signal line cross: Momentum change confirmation

### ATR (Average True Range, period 14)
Used for position sizing and SL/TP:
- ATR is the baseline volatility unit for stop placement
- The bot compares the ATR stop with recent swing structure and uses the wider stop
- `take_profit` is recomputed from the actual final stop distance to preserve the target risk/reward ratio
- ATR adapts to market volatility — stops widen in volatile conditions
- ATR% (`atr / price * 100`) is also used as a quality filter to avoid entries during abnormal volatility spikes

### Session VWAP and Bollinger Compression
The active intraday profile now also uses:
- `session_vwap`
- `vwap_distance_pct`
- `bb_squeeze`

These are used to distinguish two preferred entry styles:
- trend pullback / reclaim near VWAP
- breakout after Bollinger compression with confirmation

This is important for frequent crypto intraday trading because it reduces blind
chasing far from fair value while still allowing expansion entries after compression.

### ADX and Entry Candle Quality
The risk layer now checks trend strength and candle structure before entry:
- `ADX` helps block trades during weak directional movement and low-energy chop
- EMA stack spread helps detect compressed structure where fake breaks are common
- candle body-to-range ratio filters out weak impulse candles
- wick ratio and close location help reject candles that close poorly for the intended direction

This is designed to reduce entries that look valid to the LLM but are still too noisy for execution.

### Position Management
- The bot does not pyramid into the same symbol while an open position already exists
- After roughly `+1R` in unrealized move, the stop can be shifted to break-even with a small positive buffer
- Strong `A+` trend setups can switch into a `trend_runner` profile with a wider profit target
- `trend_runner` trades do not rush to plain break-even: they first lock a partial profit, then tighten further after `+2R`
- when the review layer is active, an already open symbol is passed to a dedicated `position-review` prompt instead of a fresh-entry prompt
- the review agent can only return `HOLD`, `MOVE_STOP`, `REDUCE`, or `CLOSE`
- the review agent cannot add to the position and cannot widen the stop
- partial exits are accounted separately from the final close so analytics keep the true realized result
- review decisions are stored in `position_review_events` and later shown on diagnostics

### Adaptive Management Style
The position-review agent also labels each review with one of three styles:
- `AGGRESSIVE`: strong trend still alive, higher timeframes aligned, let the trade breathe
- `BALANCED`: normal management mode
- `CONSERVATIVE`: momentum is degrading, conflict is rising, protect capital earlier

The selected style changes the thresholds for:
- when a stop move is accepted
- when a partial reduction is allowed
- when an early close is justified

This keeps management adaptive without giving the LLM unlimited execution freedom.

### Volume Change
Percentage change vs previous candle. Significant volume increase (>50%)
on a directional move confirms the signal quality.

### Volume vs Average
The system also compares the current candle volume with the rolling average volume.
This gives the LLM better context than a single-candle volume delta.

### Follow-Through Quality
The risk layer now blocks weak continuation entries when the move lacks fresh
participation:
- continuation direction is trend-following
- current volume is materially below average
- ADX is not strong enough to compensate
- confidence is only moderate

This is intentionally conservative. Strong trend setups with high ADX can still
pass even if the current candle volume is not above average.

### Spread Filter
Bid/ask spread is included in the snapshot and checked again by the risk engine.
If the spread is too wide at entry time, the trade is blocked even if the LLM likes the setup.

## LLM Signal Quality

The system requires multiple confluences for a high-confidence signal:

**High-quality BUY signal example:**
- Strong uptrend (EMA9 > EMA21 > EMA50)
- 15m / 1h not in strong downtrend
- RSI in 40–65 range (not overbought)
- MACD histogram positive and increasing
- price interacts constructively with session VWAP
- volume above average or derivatives support
- Confidence ≥ 0.75

**Auto-HOLD conditions:**
- Any validation error in LLM response
- Confidence < MIN_CONFIDENCE (active intraday baseline: 0.58)
- Bot is paused or in safe mode
- Daily limits reached
- Symbol in cooldown
- LLM signal conflicts with strong EMA trend
- BUY in overbought RSI / SELL in oversold RSI
- Signal conflicts with higher timeframe trend
- Spread above the entry threshold
- ATR% above the entry volatility threshold
- Symbol cool-off active after losing streak
- Global cool-off active after losing streak

## Risk/Reward Philosophy

This system targets a 1:2 minimum risk/reward ratio. ATR still seeds the stop,
but the final distance can widen if recent price structure requires more room.
This means the system can be profitable with a win rate as low as 35%:
- Win 35% of trades at 2:1 = (0.35 × 2) - (0.65 × 1) = +0.05 per trade

Current intraday defaults:
- Never risk more than 4% of balance as margin allocation on one trade
- Stop if daily losses exceed 2% of balance
- Maximum 30 trades per day
- 10-minute cooldown between trades per symbol in the base profile
- Fixed leverage fallback is explicitly controlled by runtime setting `TRADING_LEVERAGE`
- If auto-leverage is disabled, the project falls back to the fixed leverage value

### Dynamic Leverage and Capital Allocation
If `AUTO_LEVERAGE_ENABLED=true`, the bot no longer stays at fixed `1x`.

It computes a quality score from:
- confidence
- base trend alignment
- higher timeframe alignment
- spread quality
- ATR% volatility quality
- volume vs average
- market regime

Then it derives:
- leverage in the configured range (runtime configurable)
- margin allocation between `MIN_POSITION_SIZE_PCT` and `MAX_POSITION_SIZE_PCT`

This means the system uses more capital only on cleaner setups and keeps weaker valid setups smaller.
For top-tier trend setups, the sizing score can be boosted further instead of globally loosening filters.

### Trend Runner Profile
For very strong aligned trend setups, the risk engine can switch from `standard` to `trend_runner`.

The profile requires:
- strong local trend alignment
- market regime = `trend`
- high `setup score`
- volume confirmation
- acceptable higher-timeframe alignment

When active, it can:
- use a higher target `reward_to_risk`
- push sizing closer to the configured max limits
- manage the stop in two phases: partial-profit lock, then tighter protection after the move extends

### Risk-To-Stop Position Sizing
The final notional is now constrained by stop distance:

- the bot computes a monetary risk budget from `MAX_RISK_PER_TRADE_PCT`
- the stop-loss distance converts that risk budget into the maximum allowed notional
- the result is then capped again by available margin and selected leverage

In practice this is much safer than sizing only from a balance percentage:
- wider stops automatically reduce notional
- tighter stops allow more notional, but still within the risk budget
- leverage no longer blindly increases risk if the stop is far away

### LLM Spend Control
- `LLM_ONLY_ON_NEW_CANDLE=true` prevents repeated calls on the same candle
- The dashboard records prompt/completion tokens and estimated USD cost
- Optional runtime caps `LLM_MAX_DAILY_COST_USD` and `LLM_MAX_DAILY_TOKENS` can stop new LLM calls once the daily budget is exhausted

## Safe Mode

Safe mode is triggered automatically when:
- Exchange API is unreachable
- Can also be manually activated via Telegram or API

In safe mode:
- No new trades are opened
- Existing positions continue being monitored for SL/TP
- Manual deactivation required via API or Telegram

## Losing Streak Cool-Off

The system now tracks losing streaks in Redis:
- per symbol
- globally

If too many stop-loss exits occur in sequence:
- the symbol can be temporarily blocked
- or all new entries can be temporarily blocked

This is designed to reduce repeated entries during unstable market conditions or strategy degradation.
