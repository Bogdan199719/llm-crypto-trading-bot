"""
DeepSeek LLM service via OpenAI-compatible API.
The LLM is ONLY an analytical module — it cannot directly execute trades.
SL/TP and position sizing are computed separately in RiskManager.
"""
import json
import re
import time

from openai import AsyncOpenAI

from app.config import Settings
from app.utils.exceptions import LLMConnectionError, LLMError
from app.utils.logging_config import get_logger

logger = get_logger(__name__)

JSON_REPAIR_PROMPT = """You repair broken JSON emitted by another model.
Rules:
1. Return ONLY valid JSON.
2. Preserve the original trading meaning as closely as possible.
3. If some text is truncated, infer the missing closing structure conservatively.
4. Do not add commentary outside JSON.
5. Keep the same top-level schema when it is obvious from the input."""

# System prompt enforces strict JSON schema output.
# The model is given full market context but cannot trigger actions directly.
SYSTEM_PROMPT = """You are an expert quantitative crypto market analyst.
Your task is to analyze the provided market data snapshot and output a trading signal.

CRITICAL RULES:
1. You MUST respond with ONLY valid JSON — no markdown, no explanation outside JSON.
2. Your response will be parsed programmatically. Any text outside JSON causes a HOLD decision.
3. You are an ANALYST ONLY. You do not execute trades. A separate risk engine validates your signal.
4. Be decisive. Identify clear setups and commit to a direction. Only use HOLD when signals genuinely conflict.
5. Consider the full picture: trend, higher-timeframe trend, momentum (RSI/MACD), volatility (ATR/ATR%), volume, spread, market regime, session VWAP distance, Bollinger squeeze/expansion, portfolio state, derivatives context, orderbook imbalance, taker trade flow, basis/premium, and optional news/macro context.
6. `recent_candles` and similar short series are ordered oldest -> newest.
7. If `portfolio.active_positions` already shows exposure in the same symbol, prefer HOLD. No pyramiding.
8. If `portfolio.current_symbol_position` is present, treat it as a position-management review. Stay consistent with the existing plan unless momentum or regime has clearly broken.
9. If `reflection.feedback_summary` shows repeated `noise_stop`, avoid very tight stop ideas and avoid chasing stretched entries.
10. If `reflection.feedback_summary` shows repeated `wrong_direction`, require stronger higher-timeframe alignment before taking the same side again.

JSON SCHEMA (respond exactly in this format):
{
  "direction": "BUY" | "SELL" | "HOLD",
  "confidence": <float between 0.0 and 1.0>,
  "reasoning": "<short explanation in Russian, max 300 characters>",
  "key_factors": ["<short factor in Russian>", "<short factor in Russian>", "<short factor in Russian>"],
  "trade_plan": {
    "entry_type": "MARKET" | "LIMIT",
    "entry_price": <number or null>,
    "stop_loss": <number or null>,
    "take_profit": <number or null>,
    "time_in_force": "GTC" | "IOC" | "POST_ONLY",
    "cancel_if_not_filled_minutes": <integer or null>
  }
}

LANGUAGE RULES:
- You may reason internally in any language.
- Final user-facing fields `reasoning` and `key_factors` MUST be in natural Russian.
- Keep wording short, clear, and suitable for a trading dashboard.

SIGNAL RULES:
- Prefer BUY when local EMA trend is `strong_uptrend` and at least 2 of these confirmations support the setup: RSI < 72, MACD positive or crossing up, StochRSI K >= D, price is near/reclaiming session VWAP, price is not overextended (bb_pct < 0.95 and vwap_distance_pct not excessively stretched), or volume/derivatives support the move.
- Prefer SELL when local EMA trend is `strong_downtrend` and at least 2 of these confirmations support the setup: RSI > 28, MACD negative or crossing down, StochRSI K <= D, price is near/rejecting session VWAP, price is not overextended (bb_pct > 0.05 and vwap_distance_pct not excessively stretched), or volume/derivatives support the move.
- Treat two intraday setups as valid: pullback/reclaim around session VWAP in trend, and breakout from Bollinger compression when volume and derivatives confirm.
- BUY on `potential_reversal_up` only if RSI oversold (<35), StochRSI K crossing above D from below 20, AND bb_pct < 0.25. All three required.
- SELL on `potential_reversal_down` only if RSI overbought (>65), StochRSI K crossing below D from above 80, AND bb_pct > 0.75. All three required.
- HOLD is correct when trend is unclear, higher timeframes directly oppose the trade, or 4+ major signals conflict. Do not default to HOLD just because one confirmation is missing.
- BUY and SELL signals are equally valid. In downtrending conditions, SELL is preferred over BUY. Do not bias toward BUY.
- Higher timeframe conflict (15m/1h opposing the local 5m direction) -> reduce confidence by 0.05 or use HOLD only when the conflict is strong and local confirmation is weak.
- If `higher_timeframes` shows `strong_downtrend` on 1h AND you want to BUY → use HOLD.
- If `higher_timeframes` shows `strong_uptrend` on 1h AND you want to SELL → use HOLD.
- confidence >= 0.72: strong trend plus 4+ aligned confirmations
- confidence 0.60-0.71: trend plus 2-3 aligned confirmations and acceptable timing
- confidence 0.55-0.59: workable but marginal setup, mainly allowed for clean VWAP pullback or squeeze breakout
- confidence < 0.55: weak signal - prefer HOLD
- If portfolio already has maximum open positions, use HOLD
- Respect current portfolio state. No pyramiding.
- When `portfolio.current_symbol_position` exists, use HOLD unless momentum has clearly reversed.
- If `news_macro.macro.event_risk` is `high`, use HOLD unless confluence is unusually strong (>= 0.75).
- Do NOT recommend trading if daily_trade_count is near limit
- When direction is BUY or SELL, include a realistic `trade_plan`.
- `entry_type=MARKET`: set `entry_price` near current market price.
- `entry_type=LIMIT`: use only for a clear pullback/retest idea, not far from current price.
- `stop_loss` must be on the correct side of the entry and should usually reflect volatility/structure, not a random fixed distance.
- `take_profit` should imply at least sensible reward relative to stop distance.
- If you are uncertain about levels, still provide the best conservative plan instead of leaving fields empty.
"""


class DeepSeekService:
    def __init__(self, settings: Settings):
        self._settings = settings
        self._client = AsyncOpenAI(
            api_key=settings.DEEPSEEK_API_KEY,
            base_url="https://api.deepseek.com",
            timeout=settings.DEEPSEEK_TIMEOUT,
        )

    @staticmethod
    def _extract_json_candidate(raw_content: str) -> str:
        content = (raw_content or "").strip()
        if content.startswith("```"):
            lines = content.splitlines()
            if lines and lines[0].startswith("```"):
                lines = lines[1:]
            if lines and lines[-1].startswith("```"):
                lines = lines[:-1]
            content = "\n".join(lines).strip()

        start = content.find("{")
        end = content.rfind("}")
        if start != -1 and end != -1 and end >= start:
            return content[start:end + 1]
        return content

    @classmethod
    def _repair_truncated_candidate(cls, raw_content: str) -> str:
        candidate = cls._extract_json_candidate(raw_content)
        if not candidate:
            return ""
        repaired = candidate.strip()
        if not repaired.startswith("{"):
            return repaired
        quote_count = repaired.count('"') - repaired.count('\\"')
        if quote_count % 2 == 1:
            repaired += '"'
        brace_balance = repaired.count("{") - repaired.count("}")
        if brace_balance > 0:
            repaired += "}" * brace_balance
        return repaired

    @classmethod
    def _parse_json_content(cls, raw_content: str) -> dict:
        candidates = [
            raw_content,
            cls._extract_json_candidate(raw_content),
            cls._repair_truncated_candidate(raw_content),
        ]
        seen: set[str] = set()
        last_error: json.JSONDecodeError | None = None
        for candidate in candidates:
            if candidate in seen or not candidate:
                continue
            seen.add(candidate)
            try:
                parsed = json.loads(candidate)
                if isinstance(parsed, dict):
                    return parsed
            except json.JSONDecodeError as e:
                last_error = e
        if last_error is not None:
            raise last_error
        raise json.JSONDecodeError("No JSON object found", raw_content or "", 0)

    @staticmethod
    def _extract_string_field(content: str, field: str) -> str | None:
        pattern = rf'"{re.escape(field)}"\s*:\s*"'
        match = re.search(pattern, content)
        if not match:
            return None
        cursor = match.end()
        value_chars: list[str] = []
        while cursor < len(content):
            char = content[cursor]
            if char == "\\" and cursor + 1 < len(content):
                value_chars.append(content[cursor + 1])
                cursor += 2
                continue
            if char == '"':
                remainder = content[cursor + 1:]
                if re.match(r'\s*[,}]', remainder):
                    break
                value_chars.append(char)
                cursor += 1
                continue
            value_chars.append(char)
            cursor += 1
        value = "".join(value_chars).strip()
        return value or None

    @staticmethod
    def _extract_enum_string_field(
        content: str,
        field: str,
        allowed: set[str],
    ) -> str | None:
        match = re.search(
            rf'"{re.escape(field)}"\s*:\s*"([A-Za-z_]+)"',
            content,
        )
        if not match:
            return None
        value = match.group(1)
        return value if value in allowed else None

    @staticmethod
    def _extract_float_field(content: str, field: str) -> float | None:
        match = re.search(
            rf'"{re.escape(field)}"\s*:\s*(-?\d+(?:\.\d+)?)',
            content,
        )
        if not match:
            return None
        try:
            return float(match.group(1))
        except ValueError:
            return None

    @staticmethod
    def _extract_bool_field(content: str, field: str) -> bool | None:
        match = re.search(
            rf'"{re.escape(field)}"\s*:\s*(true|false)',
            content,
            flags=re.IGNORECASE,
        )
        if not match:
            return None
        return match.group(1).lower() == "true"

    @classmethod
    def _extract_string_list_field(cls, content: str, field: str) -> list[str] | None:
        match = re.search(
            rf'"{re.escape(field)}"\s*:\s*\[(.*?)\]',
            content,
            flags=re.DOTALL,
        )
        if not match:
            return None
        items = re.findall(r'"([^"\\]*(?:\\.[^"\\]*)*)"', match.group(1))
        if not items:
            return []
        return [item.replace('\\"', '"').strip() for item in items if item.strip()]

    @classmethod
    def _salvage_json_by_stage(cls, raw_content: str, stage: str) -> dict | None:
        content = cls._repair_truncated_candidate(raw_content)
        if not content:
            return None

        if stage in {"single_agent", "final", "entry"}:
            direction = cls._extract_enum_string_field(content, "direction", {"BUY", "SELL", "HOLD"})
            confidence = cls._extract_float_field(content, "confidence")
            reasoning = cls._extract_string_field(content, "reasoning")
            if direction is None or confidence is None or not reasoning:
                return None
            parsed = {
                "direction": direction,
                "confidence": confidence,
                "reasoning": reasoning,
                "key_factors": cls._extract_string_list_field(content, "key_factors") or [],
            }
            trade_plan: dict[str, object] = {}
            entry_type = cls._extract_enum_string_field(content, "entry_type", {"MARKET", "LIMIT"})
            if entry_type is not None:
                trade_plan["entry_type"] = entry_type
            entry_price = cls._extract_float_field(content, "entry_price")
            stop_loss = cls._extract_float_field(content, "stop_loss")
            take_profit = cls._extract_float_field(content, "take_profit")
            tif = cls._extract_enum_string_field(content, "time_in_force", {"GTC", "IOC", "POST_ONLY"})
            cancel_minutes = cls._extract_float_field(content, "cancel_if_not_filled_minutes")
            if entry_price is not None:
                trade_plan["entry_price"] = entry_price
            if stop_loss is not None:
                trade_plan["stop_loss"] = stop_loss
            if take_profit is not None:
                trade_plan["take_profit"] = take_profit
            if tif is not None:
                trade_plan["time_in_force"] = tif
            if cancel_minutes is not None:
                trade_plan["cancel_if_not_filled_minutes"] = int(cancel_minutes)
            if trade_plan:
                parsed["trade_plan"] = trade_plan
            return parsed

        if stage == "regime":
            regime = cls._extract_enum_string_field(
                content,
                "regime",
                {"trend_up", "trend_down", "range", "high_volatility", "unclear"},
            )
            bias = cls._extract_enum_string_field(content, "bias", {"bullish", "bearish", "neutral"})
            confidence = cls._extract_float_field(content, "confidence")
            reasoning = cls._extract_string_field(content, "reasoning")
            if regime is None or bias is None or confidence is None or not reasoning:
                return None
            return {
                "regime": regime,
                "bias": bias,
                "confidence": confidence,
                "reasoning": reasoning,
            }

        if stage == "critic":
            allow_trade = cls._extract_bool_field(content, "allow_trade")
            reasoning = cls._extract_string_field(content, "reasoning")
            confidence_penalty = cls._extract_float_field(content, "confidence_penalty")
            if allow_trade is None or reasoning is None or confidence_penalty is None:
                return None
            return {
                "allow_trade": allow_trade,
                "risk_flags": cls._extract_string_list_field(content, "risk_flags") or [],
                "reasoning": reasoning,
                "confidence_penalty": confidence_penalty,
            }

        return None

    async def _create_completion(self, messages: list[dict], max_tokens: int | None = None):
        return await self._client.chat.completions.create(
            model=self._settings.DEEPSEEK_MODEL,
            messages=messages,
            max_tokens=max_tokens or self._settings.DEEPSEEK_MAX_TOKENS,
            temperature=self._settings.DEEPSEEK_TEMPERATURE,
            response_format={"type": "json_object"},
        )

    async def _repair_json_response(self, raw_content: str) -> tuple[dict, str, int, int]:
        response = await self._create_completion(
            [
                {"role": "system", "content": JSON_REPAIR_PROMPT},
                {"role": "user", "content": raw_content[:4000]},
            ],
            max_tokens=max(int(self._settings.DEEPSEEK_MAX_TOKENS), 320),
        )
        if not response.choices:
            raise LLMError("DeepSeek repair returned empty choices list")
        repaired_content = response.choices[0].message.content or ""
        parsed = self._parse_json_content(repaired_content)
        return (
            parsed,
            repaired_content,
            response.usage.prompt_tokens if response.usage else 0,
            response.usage.completion_tokens if response.usage else 0,
        )

    async def _run_prompt(self, system_prompt: str, payload: dict, stage: str = "single_agent") -> dict:
        """
        Send a structured payload to DeepSeek using the provided system prompt.
        """
        user_message = json.dumps(
            payload,
            default=str,
            ensure_ascii=False,
            separators=(",", ":"),
        )

        start_time = time.monotonic()
        try:
            response = await self._create_completion(
                [
                    {"role": "system", "content": system_prompt},
                    {"role": "user", "content": user_message},
                ],
            )
        except Exception as e:
            error_type = type(e).__name__
            if "connect" in str(e).lower() or "timeout" in str(e).lower():
                raise LLMConnectionError(f"DeepSeek API unreachable: {e}") from e
            raise LLMError(f"DeepSeek API error ({error_type}): {e}") from e

        total_prompt_tokens = response.usage.prompt_tokens if response.usage else 0
        total_completion_tokens = response.usage.completion_tokens if response.usage else 0

        if not response.choices:
            raise LLMError("DeepSeek returned empty choices list")
        raw_content = response.choices[0].message.content or ""

        try:
            parsed = self._parse_json_content(raw_content)
        except json.JSONDecodeError as first_error:
            salvaged = self._salvage_json_by_stage(raw_content, stage)
            if salvaged is not None:
                logger.warning(
                    "llm_invalid_json_salvaged",
                    stage=stage,
                    error=str(first_error),
                    content_preview=raw_content[:200],
                )
                parsed = salvaged
            else:
                logger.warning(
                    "llm_invalid_json_retrying",
                    stage=stage,
                    error=str(first_error),
                    content_preview=raw_content[:200],
                )
                try:
                    retry_response = await self._create_completion(
                        [
                            {"role": "system", "content": system_prompt},
                            {"role": "user", "content": user_message},
                        ],
                    )
                    total_prompt_tokens += retry_response.usage.prompt_tokens if retry_response.usage else 0
                    total_completion_tokens += retry_response.usage.completion_tokens if retry_response.usage else 0
                    if not retry_response.choices:
                        raise LLMError("DeepSeek retry returned empty choices list")
                    raw_content = retry_response.choices[0].message.content or ""
                    try:
                        parsed = self._parse_json_content(raw_content)
                    except json.JSONDecodeError:
                        salvaged = self._salvage_json_by_stage(raw_content, stage)
                        if salvaged is None:
                            raise
                        logger.warning(
                            "llm_retry_json_salvaged",
                            stage=stage,
                            content_preview=raw_content[:200],
                        )
                        parsed = salvaged
                except Exception as retry_error:
                    logger.warning(
                        "llm_invalid_json_repairing",
                        stage=stage,
                        retry_error=str(retry_error),
                        content_preview=raw_content[:200],
                    )
                    try:
                        repaired, repaired_raw, repair_prompt_tokens, repair_completion_tokens = (
                            await self._repair_json_response(raw_content)
                        )
                    except Exception as repair_error:
                        raise LLMError(
                            f"DeepSeek returned invalid JSON: {first_error}\nContent: {raw_content[:200]}"
                        ) from repair_error
                    parsed = repaired
                    raw_content = repaired_raw
                    total_prompt_tokens += repair_prompt_tokens
                    total_completion_tokens += repair_completion_tokens

        latency_ms = int((time.monotonic() - start_time) * 1000)

        event_name = "llm_analyzed" if stage == "final" else "llm_stage_analyzed"
        logger.info(
            event_name,
            stage=stage,
            direction=parsed.get("direction"),
            confidence=parsed.get("confidence"),
            latency_ms=latency_ms,
            prompt_tokens=total_prompt_tokens,
            completion_tokens=total_completion_tokens,
        )

        return {
            "parsed": parsed,
            "raw": raw_content,
            "prompt_tokens": total_prompt_tokens,
            "completion_tokens": total_completion_tokens,
            "latency_ms": latency_ms,
        }

    async def analyze(self, snapshot: dict) -> dict:
        """
        Send market snapshot to DeepSeek and return parsed analysis.
        """
        return await self._run_prompt(SYSTEM_PROMPT, snapshot, stage="final")

    async def ping(self) -> bool:
        """Health check: send a minimal request to verify API connectivity."""
        try:
            response = await self._client.chat.completions.create(
                model=self._settings.DEEPSEEK_MODEL,
                messages=[{"role": "user", "content": '{"test": true}'}],
                max_tokens=10,
                response_format={"type": "json_object"},
            )
            return bool(response.choices)
        except Exception:
            return False
