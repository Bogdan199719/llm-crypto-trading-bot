from __future__ import annotations

from datetime import datetime, timedelta, timezone

from fastapi import APIRouter, Depends, Form, HTTPException, Request
from fastapi.responses import HTMLResponse, JSONResponse, RedirectResponse
from fastapi.templating import Jinja2Templates
from sqlalchemy import desc, func, select
from sqlalchemy.ext.asyncio import AsyncSession

from app.database import get_db
from app.models.bot_state import BotState
from app.models.error_log import ErrorLog
from app.models.llm_signal import LLMSignal
from app.models.market_snapshot import MarketSnapshot
from app.models.order import Order
from app.models.position import Position
from app.models.position_review_event import PositionReviewEvent
from app.models.shadow_decision import ShadowDecision
from app.models.system_event import SystemEvent
from app.models.trade import Trade
from app.models.trade_decision import TradeDecision
from app.services.position_sync_service import build_position_sync_snapshot
from app.services.runtime_settings import (
    EDITABLE_SETTINGS,
    SCHEDULER_RELOAD_KEYS,
    delete_override,
    get_runtime_settings,
    get_serialized_settings,
    set_override,
    validate_override_value,
)
from app.utils.enums import EventType
from app.utils.llm_cost import estimate_deepseek_cost_usd
from app.utils.presentation import (
    decision_action_label,
    direction_label,
    humanize_reason,
    order_status_label,
    risk_check_label,
    translate_llm_factors,
    translate_llm_text,
)
from app.web.auth import get_session_username, is_authenticated

router = APIRouter()
templates = Jinja2Templates(directory="app/templates")

def _confidence_bucket(confidence: float | None) -> str:
    if confidence is None:
        return "N/A"
    if confidence < 0.65:
        return "<65%"
    if confidence < 0.75:
        return "65-74%"
    if confidence < 0.85:
        return "75-84%"
    return "85%+"


def _market_regime(snapshot: MarketSnapshot | None) -> str:
    if not snapshot:
        return "unknown"
    raw = snapshot.raw_data or {}
    indicators = raw.get("indicators") or {}
    return str(indicators.get("market_regime") or "unknown")


def _setup_score_bucket(decision: TradeDecision | None) -> str:
    if not decision:
        return "N/A"
    try:
        score = float(((decision.risk_checks or {}).get("setup_score") or {}).get("value"))
    except (TypeError, ValueError):
        return "N/A"
    if score < 0.50:
        return "<0.50"
    if score < 0.60:
        return "0.50-0.59"
    if score < 0.70:
        return "0.60-0.69"
    return "0.70+"


def _extract_setup_score_components(decision: TradeDecision | None) -> list[tuple[str, float]]:
    if not decision:
        return []
    raw_components = ((decision.risk_checks or {}).get("setup_score") or {}).get("components") or []
    components: list[tuple[str, float]] = []
    for item in raw_components:
        if not isinstance(item, dict):
            continue
        label = str(item.get("label") or "").strip()
        if not label:
            continue
        try:
            value = float(item.get("value"))
        except (TypeError, ValueError):
            continue
        components.append((label, value))
    return components


def _build_setup_score_weights(runtime_settings) -> list[dict[str, str | float]]:
    return [
        {"label": "Confidence", "value": float(runtime_settings.SETUP_SCORE_WEIGHT_CONFIDENCE)},
        {"label": "Trend", "value": float(runtime_settings.SETUP_SCORE_WEIGHT_TREND_ALIGNMENT)},
        {"label": "Regime", "value": float(runtime_settings.SETUP_SCORE_WEIGHT_MARKET_REGIME)},
        {"label": "ATR", "value": float(runtime_settings.SETUP_SCORE_WEIGHT_ATR_QUALITY)},
        {"label": "Spread", "value": float(runtime_settings.SETUP_SCORE_WEIGHT_SPREAD_QUALITY)},
        {"label": "Volume", "value": float(runtime_settings.SETUP_SCORE_WEIGHT_VOLUME_CONFIRMATION)},
        {"label": "HTF", "value": float(runtime_settings.SETUP_SCORE_WEIGHT_HTF_ALIGNMENT)},
        {"label": "Open Interest", "value": float(runtime_settings.SETUP_SCORE_WEIGHT_OPEN_INTEREST)},
        {"label": "Crowd", "value": float(runtime_settings.SETUP_SCORE_WEIGHT_CROWD_POSITIONING)},
        {"label": "Premium", "value": float(runtime_settings.SETUP_SCORE_WEIGHT_PREMIUM_ALIGNMENT)},
        {"label": "Memory penalty", "value": float(runtime_settings.SETUP_SCORE_WEIGHT_RECENT_MEMORY_PENALTY)},
    ]


def _build_setup_score_calibration(analytics: dict[str, list[dict]], runtime_settings) -> list[dict[str, str | float | int]]:
    current_weights = {item["label"]: float(item["value"]) for item in _build_setup_score_weights(runtime_settings)}
    by_component = {
        str(item["name"]): {
            "positive": item if item.get("sign") == "positive" else None,
            "negative": item if item.get("sign") == "negative" else None,
        }
        for item in analytics.get("setup_components", [])
    }
    for item in analytics.get("setup_components", []):
        bucket = by_component.setdefault(str(item["name"]), {"positive": None, "negative": None})
        bucket[str(item.get("sign"))] = item

    component_map = {
        "confidence": "Confidence",
        "trend_alignment": "Trend",
        "market_regime": "Regime",
        "atr_quality": "ATR",
        "spread_quality": "Spread",
        "volume_confirmation": "Volume",
        "htf_alignment": "HTF",
        "open_interest": "Open Interest",
        "crowd_positioning": "Crowd",
        "premium_alignment": "Premium",
        "recent_trade_memory": "Memory penalty",
    }
    recommendations: list[dict[str, str | float | int]] = []
    for key, label in component_map.items():
        positive = by_component.get(key, {}).get("positive")
        negative = by_component.get(key, {}).get("negative")
        current = current_weights.get(label, 0.0)
        pos_trades = int((positive or {}).get("trades") or 0)
        neg_trades = int((negative or {}).get("trades") or 0)
        observations = pos_trades + neg_trades
        recommended = current
        rationale = "Недостаточно данных"
        action = "keep"
        if observations >= 3 and positive and negative:
            edge = (
                (float(positive.get("win_rate", 0.0)) - float(negative.get("win_rate", 0.0))) / 100.0
                + (float(positive.get("avg_pnl", 0.0)) - float(negative.get("avg_pnl", 0.0)))
            )
            if edge >= 0.10:
                recommended = round(min(current + 0.01, 1.0), 2)
                rationale = "Положительный вклад компонента даёт лучший win rate / avg PnL"
                action = "increase"
            elif edge <= -0.10:
                recommended = round(max(current - 0.01, 0.0), 2)
                rationale = "Положительный вклад компонента пока ухудшает результат"
                action = "decrease"
            else:
                rationale = "Статистика смешанная, сильного смещения пока нет"
        recommendations.append(
            {
                "component_key": key,
                "label": label,
                "current": current,
                "recommended": recommended,
                "delta": round(recommended - current, 2),
                "observations": observations,
                "action": action,
                "rationale": rationale,
            }
        )
    return recommendations


def _build_setup_score_status(calibration: list[dict[str, str | float | int]]) -> dict[str, object]:
    enough_data = [item for item in calibration if int(item.get("observations", 0)) >= 3]
    increases = [item for item in enough_data if item.get("action") == "increase"]
    decreases = [item for item in enough_data if item.get("action") == "decrease"]

    if not enough_data:
        return {
            "level": "muted",
            "title": "Пока ничего менять не нужно",
            "message": "У бота ещё мало статистики по закрытым сделкам. Сначала нужно накопить больше истории, потом уже перенастраивать веса.",
            "highlights": [],
        }

    if not increases and not decreases:
        return {
            "level": "success",
            "title": "Текущие веса выглядят нормально",
            "message": "По накопленной статистике сильного перекоса пока не видно. Боту лучше продолжать работать в текущей конфигурации.",
            "highlights": [],
        }

    ranked = sorted(
        [*increases, *decreases],
        key=lambda item: (abs(float(item.get("delta", 0.0))), int(item.get("observations", 0))),
        reverse=True,
    )
    highlights = []
    for item in ranked[:3]:
        direction = "слегка усилить" if item.get("action") == "increase" else "слегка ослабить"
        highlights.append(
            f"{item.get('label')}: {direction} ({int(item.get('observations', 0))} наблюдений)"
        )

    return {
        "level": "warning",
        "title": "Есть кандидаты на осторожную подстройку",
        "message": "Статистика уже начала подсказывать, какие факторы стоит немного усилить или ослабить. Но менять веса резко всё ещё не нужно.",
        "highlights": highlights,
    }


def _build_analytics_groups(rows: list[tuple[Trade, TradeDecision, LLMSignal | None, MarketSnapshot | None]]) -> dict[str, list[dict]]:
    groups = {
        "confidence": {},
        "setup_score": {},
        "setup_components": {},
        "regime": {},
        "symbol": {},
    }

    for trade, decision, signal, snapshot in rows:
        pnl = float(trade.pnl_usd or 0.0)
        confidence_bucket = _confidence_bucket(signal.confidence if signal else None)
        setup_score_bucket = _setup_score_bucket(decision)
        regime = _market_regime(snapshot)
        symbol = trade.symbol
        row_data = {
            "pnl": pnl,
            "win": pnl > 0,
            "loss": pnl < 0,
        }
        for group_name, key in (
            ("confidence", confidence_bucket),
            ("setup_score", setup_score_bucket),
            ("regime", regime),
            ("symbol", symbol),
        ):
            bucket = groups[group_name].setdefault(
                key,
                {"name": key, "trades": 0, "wins": 0, "losses": 0, "total_pnl": 0.0},
            )
            bucket["trades"] += 1
            bucket["wins"] += int(row_data["win"])
            bucket["losses"] += int(row_data["loss"])
            bucket["total_pnl"] += pnl

        for label, value in _extract_setup_score_components(decision):
            sign = "positive" if value >= 0 else "negative"
            key = f"{label}|{sign}"
            bucket = groups["setup_components"].setdefault(
                key,
                {
                    "name": label,
                    "sign": sign,
                    "trades": 0,
                    "wins": 0,
                    "losses": 0,
                    "total_pnl": 0.0,
                    "contribution_sum": 0.0,
                },
            )
            bucket["trades"] += 1
            bucket["wins"] += int(row_data["win"])
            bucket["losses"] += int(row_data["loss"])
            bucket["total_pnl"] += pnl
            bucket["contribution_sum"] += value

    for group_name in groups:
        normalized = []
        for bucket in groups[group_name].values():
            trades = bucket["trades"] or 1
            bucket["win_rate"] = round(bucket["wins"] / trades * 100, 2)
            bucket["avg_pnl"] = round(bucket["total_pnl"] / trades, 4)
            bucket["total_pnl"] = round(bucket["total_pnl"], 4)
            if group_name == "setup_components":
                bucket["avg_contribution"] = round(bucket["contribution_sum"] / trades, 4)
            normalized.append(bucket)
        if group_name == "setup_components":
            normalized.sort(
                key=lambda item: (item["avg_pnl"], item["win_rate"], item["trades"]),
                reverse=True,
            )
        else:
            normalized.sort(key=lambda item: (item["total_pnl"], item["trades"]), reverse=True)
        groups[group_name] = normalized

    return groups


def _universe_reason(candidate) -> str:
    reasons: list[str] = []
    if getattr(candidate, "execution_headroom", 0.0) >= 1.5:
        reasons.append("комфортно исполнима")
    elif getattr(candidate, "execution_headroom", 0.0) >= 1.1:
        reasons.append("проходит по размеру счёта")
    if abs(getattr(candidate, "change_pct", 0.0)) >= 4:
        reasons.append("есть движение")
    if getattr(candidate, "volume_usd", 0.0) >= 100_000_000:
        reasons.append("сильный объём")
    if getattr(candidate, "spread_pct", 0.0) <= 0.02:
        reasons.append("узкий спред")
    return ", ".join(reasons[:3]) if reasons else "базовый кандидат universe"


def _build_reject_summary(decisions: list[TradeDecision]) -> tuple[list[dict[str, object]], list[dict[str, object]]]:
    buckets: dict[str, dict[str, object]] = {}
    recent_rows: list[dict[str, object]] = []

    for decision in decisions:
        if decision.action != "REJECT":
            continue
        risk_checks = decision.risk_checks or {}
        failed = []
        for name, info in risk_checks.items():
            if isinstance(info, dict) and not info.get("passed", True):
                failed.append(
                    {
                        "name": name,
                        "reason": humanize_reason(str(info.get("reason") or name)),
                    }
                )
        if not failed:
            failed = [{
                "name": "reject",
                "reason": humanize_reason(decision.reject_reason or "Сделка отклонена"),
            }]

        for item in failed:
            bucket = buckets.setdefault(
                item["name"],
                {"name": item["name"], "label": risk_check_label(item["name"]), "count": 0, "sample_reason": item["reason"]},
            )
            bucket["count"] = int(bucket["count"]) + 1
            if not bucket.get("sample_reason"):
                bucket["sample_reason"] = item["reason"]

        recent_rows.append(
            {
                "symbol": decision.symbol,
                "primary_reason": failed[0]["reason"],
                "created_at": decision.created_at,
            }
        )

    summary = sorted(buckets.values(), key=lambda item: int(item["count"]), reverse=True)[:5]
    recent_rows.sort(key=lambda item: item["created_at"] or datetime.min.replace(tzinfo=timezone.utc), reverse=True)
    return summary, recent_rows[:5]


def _safe_percent(numerator: float, denominator: float) -> float:
    if denominator == 0:
        return 0.0
    return round(numerator / denominator * 100.0, 2)


def _trade_metrics(trades: list[Trade]) -> dict[str, float | int]:
    total = len(trades)
    wins = [float(t.pnl_usd or 0.0) for t in trades if (t.pnl_usd or 0.0) > 0]
    losses = [abs(float(t.pnl_usd or 0.0)) for t in trades if (t.pnl_usd or 0.0) < 0]
    total_pnl = round(sum(float(t.pnl_usd or 0.0) for t in trades), 4)
    avg_win = round(sum(wins) / len(wins), 4) if wins else 0.0
    avg_loss = round(sum(losses) / len(losses), 4) if losses else 0.0
    win_rate = round(len(wins) / total * 100.0, 2) if total else 0.0
    expectancy = round((win_rate / 100.0) * avg_win - ((100.0 - win_rate) / 100.0) * avg_loss, 4) if total else 0.0
    profit_factor = round((sum(wins) / sum(losses)), 4) if losses else (999.0 if wins else 0.0)
    return {
        "total": total,
        "wins": len(wins),
        "losses": len(losses),
        "win_rate": win_rate,
        "avg_win": avg_win,
        "avg_loss": avg_loss,
        "expectancy": expectancy,
        "profit_factor": profit_factor,
        "total_pnl": total_pnl,
    }


def _group_trade_metrics(rows: list[tuple[Trade, TradeDecision, LLMSignal | None, MarketSnapshot | None]], key_builder) -> list[dict[str, object]]:
    buckets: dict[str, list[Trade]] = {}
    for trade, decision, signal, snapshot in rows:
        key = key_builder(trade, decision, signal, snapshot)
        buckets.setdefault(str(key), []).append(trade)

    result: list[dict[str, object]] = []
    for name, trades in buckets.items():
        metrics = _trade_metrics(trades)
        result.append({"name": name, **metrics})
    result.sort(key=lambda item: (float(item["expectancy"]), float(item["total_pnl"]), int(item["total"])), reverse=True)
    return result


def _signal_diagnostics(signals: list[LLMSignal]) -> dict[str, object]:
    total = len(signals)
    actionable = [s for s in signals if s.direction in {"BUY", "SELL"}]
    holds = [s for s in signals if s.direction == "HOLD"]
    direction_mix = {
        "BUY": sum(1 for s in signals if s.direction == "BUY"),
        "SELL": sum(1 for s in signals if s.direction == "SELL"),
        "HOLD": len(holds),
    }
    per_symbol_last: dict[str, str] = {}
    flips = 0
    comparisons = 0
    for signal in sorted(signals, key=lambda item: item.created_at or datetime.min.replace(tzinfo=timezone.utc)):
        if signal.direction not in {"BUY", "SELL"}:
            continue
        last = per_symbol_last.get(signal.symbol)
        if last is not None:
            comparisons += 1
            if last != signal.direction:
                flips += 1
        per_symbol_last[signal.symbol] = signal.direction
    avg_confidence = round(
        sum(float(s.confidence or 0.0) for s in actionable) / len(actionable), 4
    ) if actionable else 0.0
    return {
        "total": total,
        "actionable_rate": _safe_percent(len(actionable), total),
        "hold_rate": _safe_percent(len(holds), total),
        "avg_actionable_confidence": avg_confidence,
        "flip_flop_rate": _safe_percent(flips, comparisons) if comparisons else 0.0,
        "mix": direction_mix,
    }


def _position_review_summary(
    rows: list[tuple[PositionReviewEvent, Trade | None]],
) -> tuple[list[dict[str, object]], list[dict[str, object]], list[dict[str, object]]]:
    by_style: dict[str, dict[str, object]] = {}
    by_action: dict[str, dict[str, object]] = {}
    recent: list[dict[str, object]] = []

    for event, trade in rows:
        style_bucket = by_style.setdefault(
            event.management_style,
            {
                "name": event.management_style,
                "count": 0,
                "applied": 0,
                "avg_confidence": 0.0,
                "confidence_samples": 0,
                "closed_samples": 0,
                "closed_total_pnl": 0.0,
            },
        )
        style_bucket["count"] = int(style_bucket["count"]) + 1
        style_bucket["applied"] = int(style_bucket["applied"]) + (1 if event.applied else 0)
        style_bucket["avg_confidence"] = float(style_bucket["avg_confidence"]) + float(event.confidence or 0.0)
        style_bucket["confidence_samples"] = int(style_bucket["confidence_samples"]) + 1
        if trade is not None and trade.status != "OPEN" and trade.pnl_usd is not None:
            style_bucket["closed_samples"] = int(style_bucket["closed_samples"]) + 1
            style_bucket["closed_total_pnl"] = float(style_bucket["closed_total_pnl"]) + float(trade.pnl_usd)

        action_key = f"{event.management_style} · {event.action}"
        action_bucket = by_action.setdefault(
            action_key,
            {
                "name": action_key,
                "count": 0,
                "applied": 0,
                "avg_confidence": 0.0,
                "confidence_samples": 0,
            },
        )
        action_bucket["count"] = int(action_bucket["count"]) + 1
        action_bucket["applied"] = int(action_bucket["applied"]) + (1 if event.applied else 0)
        action_bucket["avg_confidence"] = float(action_bucket["avg_confidence"]) + float(event.confidence or 0.0)
        action_bucket["confidence_samples"] = int(action_bucket["confidence_samples"]) + 1

        recent.append(
            {
                "symbol": event.symbol,
                "style": event.management_style,
                "action": event.action,
                "applied_action": event.applied_action,
                "confidence": float(event.confidence or 0.0),
                "created_at": event.created_at,
                "reasoning": event.reasoning or "",
            }
        )

    style_rows: list[dict[str, object]] = []
    for item in by_style.values():
        conf_samples = int(item.pop("confidence_samples"))
        closed_samples = int(item.pop("closed_samples"))
        item["avg_confidence"] = round(float(item["avg_confidence"]) / conf_samples, 4) if conf_samples else 0.0
        item["applied_rate"] = _safe_percent(float(item["applied"]), float(item["count"]))
        item["avg_closed_pnl"] = (
            round(float(item["closed_total_pnl"]) / closed_samples, 4) if closed_samples else None
        )
        item["closed_trades"] = closed_samples
        style_rows.append(item)
    style_rows.sort(key=lambda row: (float(row["applied_rate"]), float(row["avg_confidence"])), reverse=True)

    action_rows: list[dict[str, object]] = []
    for item in by_action.values():
        conf_samples = int(item.pop("confidence_samples"))
        item["avg_confidence"] = round(float(item["avg_confidence"]) / conf_samples, 4) if conf_samples else 0.0
        item["applied_rate"] = _safe_percent(float(item["applied"]), float(item["count"]))
        action_rows.append(item)
    action_rows.sort(key=lambda row: (float(row["applied_rate"]), float(row["avg_confidence"])), reverse=True)

    recent.sort(key=lambda item: item["created_at"] or datetime.min.replace(tzinfo=timezone.utc), reverse=True)
    return style_rows, action_rows[:10], recent[:10]


def _position_review_recommendation(style_rows: list[dict[str, object]]) -> dict[str, object] | None:
    eligible = [
        row for row in style_rows
        if int(row.get("closed_trades") or 0) >= 3 and row.get("avg_closed_pnl") is not None
    ]
    if not eligible:
        return None

    best = max(
        eligible,
        key=lambda row: (
            float(row.get("avg_closed_pnl") or 0.0),
            float(row.get("applied_rate") or 0.0),
            float(row.get("avg_confidence") or 0.0),
            int(row.get("closed_trades") or 0),
        ),
    )
    return {
        "name": best["name"],
        "closed_trades": best["closed_trades"],
        "avg_closed_pnl": best["avg_closed_pnl"],
        "applied_rate": best["applied_rate"],
        "message": (
            f"{best['name']} сейчас выглядит сильнее по уже закрытым сделкам: "
            f"avg closed PnL {float(best['avg_closed_pnl']):+.2f} на {int(best['closed_trades'])} сделках, "
            f"apply rate {float(best['applied_rate']):.1f}%."
        ),
    }


def _lost_opportunities(decisions: list[TradeDecision]) -> list[dict[str, object]]:
    buckets: dict[str, dict[str, object]] = {}
    for decision in decisions:
        if decision.action != "REJECT":
            continue
        checks = decision.risk_checks or {}
        failed_names = [name for name, info in checks.items() if isinstance(info, dict) and not info.get("passed", True)]
        if not failed_names:
            failed_names = ["reject"]
        label = failed_names[0]
        bucket = buckets.setdefault(
            label,
            {
                "name": label,
                "label": risk_check_label(label),
                "count": 0,
                "avg_setup_score": 0.0,
                "avg_confidence": 0.0,
                "confidence_samples": 0,
                "setup_samples": 0,
            },
        )
        bucket["count"] = int(bucket["count"]) + 1
        setup_score = ((checks.get("setup_score") or {}).get("value"))
        if setup_score is not None:
            bucket["avg_setup_score"] = float(bucket["avg_setup_score"]) + float(setup_score)
            bucket["setup_samples"] = int(bucket["setup_samples"]) + 1
        confidence_reason = (checks.get("min_confidence") or {}).get("reason", "")
        try:
            if "Confidence " in confidence_reason:
                confidence = float(confidence_reason.split("Confidence ", 1)[1].split(" ", 1)[0])
                bucket["avg_confidence"] = float(bucket["avg_confidence"]) + confidence
                bucket["confidence_samples"] = int(bucket["confidence_samples"]) + 1
        except Exception:
            pass

    result: list[dict[str, object]] = []
    for item in buckets.values():
        setup_samples = int(item.pop("setup_samples"))
        confidence_samples = int(item.pop("confidence_samples"))
        item["avg_setup_score"] = round(float(item["avg_setup_score"]) / setup_samples, 4) if setup_samples else None
        item["avg_confidence"] = round(float(item["avg_confidence"]) / confidence_samples, 4) if confidence_samples else None
        result.append(item)
    result.sort(key=lambda item: int(item["count"]), reverse=True)
    return result[:8]


def _profile_matrix(rows: list[tuple[Trade, TradeDecision, LLMSignal | None, MarketSnapshot | None]]) -> list[dict[str, object]]:
    profiles = [
        {"name": "Conservative", "min_confidence": 0.72, "min_setup_score": 0.68},
        {"name": "Baseline", "min_confidence": 0.70, "min_setup_score": 0.64},
        {"name": "Balanced", "min_confidence": 0.68, "min_setup_score": 0.60},
        {"name": "Aggressive", "min_confidence": 0.65, "min_setup_score": 0.56},
    ]
    result: list[dict[str, object]] = []
    for profile in profiles:
        accepted: list[Trade] = []
        for trade, decision, signal, _ in rows:
            confidence = float((signal.confidence or 0.0) if signal else 0.0)
            setup_score = float((((decision.risk_checks or {}).get("setup_score") or {}).get("value") or 0.0))
            if confidence >= float(profile["min_confidence"]) and setup_score >= float(profile["min_setup_score"]):
                accepted.append(trade)
        metrics = _trade_metrics(accepted)
        result.append(
            {
                "name": profile["name"],
                "min_confidence": profile["min_confidence"],
                "min_setup_score": profile["min_setup_score"],
                **metrics,
            }
        )
    return result


def _shadow_profile_summary(rows: list[ShadowDecision]) -> list[dict[str, object]]:
    buckets: dict[str, dict[str, object]] = {}
    for row in rows:
        bucket = buckets.setdefault(
            row.profile_name,
            {
                "name": row.profile_name,
                "count": 0,
                "approved": 0,
                "avg_confidence": 0.0,
                "avg_setup_score": 0.0,
            },
        )
        bucket["count"] = int(bucket["count"]) + 1
        bucket["approved"] = int(bucket["approved"]) + int(bool(row.approved))
        bucket["avg_confidence"] = float(bucket["avg_confidence"]) + float(row.confidence or 0.0)
        bucket["avg_setup_score"] = float(bucket["avg_setup_score"]) + float(row.setup_score or 0.0)

    result: list[dict[str, object]] = []
    for bucket in buckets.values():
        count = int(bucket["count"]) or 1
        result.append(
            {
                "name": bucket["name"],
                "count": count,
                "approval_rate": round(int(bucket["approved"]) / count * 100.0, 2),
                "avg_confidence": round(float(bucket["avg_confidence"]) / count, 4),
                "avg_setup_score": round(float(bucket["avg_setup_score"]) / count, 4),
            }
        )
    result.sort(key=lambda item: item["approval_rate"], reverse=True)
    return result


def _shadow_attribution(
    closed_rows: list[tuple[Trade, TradeDecision, LLMSignal | None, MarketSnapshot | None]],
    shadow_rows: list[ShadowDecision],
) -> tuple[list[dict[str, object]], dict[str, object] | None]:
    shadow_by_signal: dict[int, list[ShadowDecision]] = {}
    for row in shadow_rows:
        shadow_by_signal.setdefault(row.signal_id, []).append(row)

    buckets: dict[str, dict[str, object]] = {}
    for trade, _decision, signal, snapshot in closed_rows:
        if signal is None:
            continue
        regime = _market_regime(snapshot)
        for row in shadow_by_signal.get(signal.id, []):
            profile_name = row.profile_name
            bucket = buckets.setdefault(
                profile_name,
                {
                    "name": profile_name,
                    "comparable": 0,
                    "approved_count": 0,
                    "accepted_trades": [],
                    "captured_winners": 0,
                    "missed_winners": 0,
                    "avoided_losers": 0,
                    "accepted_symbols": {},
                    "accepted_regimes": {},
                },
            )
            bucket["comparable"] = int(bucket["comparable"]) + 1
            if row.approved:
                bucket["approved_count"] = int(bucket["approved_count"]) + 1
                cast_trades = bucket["accepted_trades"]
                assert isinstance(cast_trades, list)
                cast_trades.append(trade)
                if (trade.pnl_usd or 0.0) > 0:
                    bucket["captured_winners"] = int(bucket["captured_winners"]) + 1
                accepted_symbols = bucket["accepted_symbols"]
                accepted_regimes = bucket["accepted_regimes"]
                assert isinstance(accepted_symbols, dict)
                assert isinstance(accepted_regimes, dict)
                accepted_symbols[trade.symbol] = int(accepted_symbols.get(trade.symbol, 0)) + 1
                accepted_regimes[regime] = int(accepted_regimes.get(regime, 0)) + 1
            else:
                if (trade.pnl_usd or 0.0) > 0:
                    bucket["missed_winners"] = int(bucket["missed_winners"]) + 1
                elif (trade.pnl_usd or 0.0) < 0:
                    bucket["avoided_losers"] = int(bucket["avoided_losers"]) + 1

    result: list[dict[str, object]] = []
    for bucket in buckets.values():
        accepted_trades = bucket["accepted_trades"]
        assert isinstance(accepted_trades, list)
        metrics = _trade_metrics(accepted_trades)
        comparable = int(bucket["comparable"]) or 1
        accepted_symbols = bucket["accepted_symbols"]
        accepted_regimes = bucket["accepted_regimes"]
        assert isinstance(accepted_symbols, dict)
        assert isinstance(accepted_regimes, dict)
        top_symbol = max(accepted_symbols.items(), key=lambda item: item[1])[0] if accepted_symbols else "—"
        top_regime = max(accepted_regimes.items(), key=lambda item: item[1])[0] if accepted_regimes else "—"
        result.append(
            {
                "name": bucket["name"],
                "comparable": comparable,
                "coverage_rate": round(int(bucket["approved_count"]) / comparable * 100.0, 2),
                "captured_winners": int(bucket["captured_winners"]),
                "missed_winners": int(bucket["missed_winners"]),
                "avoided_losers": int(bucket["avoided_losers"]),
                "top_symbol": top_symbol,
                "top_regime": top_regime,
                **metrics,
            }
        )

    result.sort(
        key=lambda item: (
            float(item["expectancy"]),
            float(item["total_pnl"]),
            float(item["coverage_rate"]),
            int(item["comparable"]),
        ),
        reverse=True,
    )

    recommendation = None
    eligible = [row for row in result if int(row["comparable"]) >= 3 and int(row["total"]) >= 2]
    if eligible:
        best = eligible[0]
        recommendation = {
            "name": best["name"],
            "coverage_rate": best["coverage_rate"],
            "expectancy": best["expectancy"],
            "profit_factor": best["profit_factor"],
            "comparable": best["comparable"],
            "message": (
                f"{best['name']} пока выглядит сильнее на сопоставимых закрытых сделках: "
                f"expectancy {best['expectancy']:+.3f}, PF {best['profit_factor']:.2f}, "
                f"coverage {best['coverage_rate']:.1f}%."
            ),
        }
    return result, recommendation


def require_auth(request: Request) -> RedirectResponse | None:
    if not is_authenticated(request):
        return RedirectResponse("/web/login", status_code=303)
    return None


async def _log_event(
    db: AsyncSession,
    event_type: EventType,
    actor: str,
    description: str = "",
    context: dict | None = None,
) -> None:
    db.add(
        SystemEvent(
            event_type=event_type.value,
            actor=actor,
            description=description,
            context=context,
        )
    )


async def _ensure_bot_state(db: AsyncSession) -> BotState:
    bot_state = await db.get(BotState, 1)
    if bot_state is None:
        raise HTTPException(status_code=500, detail="BotState не инициализирован")
    return bot_state


@router.get("/dashboard", response_class=HTMLResponse)
async def dashboard(request: Request, db: AsyncSession = Depends(get_db)):
    redirect = require_auth(request)
    if redirect:
        return redirect

    username = get_session_username(request)
    runtime_settings = await get_runtime_settings(db)
    bot_state = await db.get(BotState, 1)

    signals = (
        await db.execute(select(LLMSignal).order_by(desc(LLMSignal.created_at)).limit(10))
    ).scalars().all()
    positions = (
        await db.execute(
            select(Position).where(Position.is_open == True).order_by(desc(Position.created_at))  # noqa: E712
        )
    ).scalars().all()
    errors = (
        await db.execute(select(ErrorLog).order_by(desc(ErrorLog.created_at)).limit(5))
    ).scalars().all()
    events = (
        await db.execute(select(SystemEvent).order_by(desc(SystemEvent.created_at)).limit(8))
    ).scalars().all()
    latest_signal = (
        await db.execute(select(LLMSignal).order_by(desc(LLMSignal.created_at)).limit(1))
    ).scalar_one_or_none()
    latest_decision = (
        await db.execute(select(TradeDecision).order_by(desc(TradeDecision.created_at)).limit(1))
    ).scalar_one_or_none()
    latest_order = (
        await db.execute(select(Order).order_by(desc(Order.created_at)).limit(1))
    ).scalar_one_or_none()
    latest_trade = (
        await db.execute(select(Trade).order_by(desc(Trade.created_at)).limit(1))
    ).scalar_one_or_none()
    recent_decisions = (
        await db.execute(select(TradeDecision).order_by(desc(TradeDecision.created_at)).limit(30))
    ).scalars().all()
    now = datetime.now(timezone.utc)
    llm_totals = (
        await db.execute(
            select(
                func.coalesce(func.sum(LLMSignal.prompt_tokens), 0),
                func.coalesce(func.sum(LLMSignal.completion_tokens), 0),
                func.count(LLMSignal.id),
            )
        )
    ).one()
    since_24h = now - timedelta(hours=24)
    llm_last_24h = (
        await db.execute(
            select(
                func.coalesce(func.sum(LLMSignal.prompt_tokens), 0),
                func.coalesce(func.sum(LLMSignal.completion_tokens), 0),
                func.count(LLMSignal.id),
            ).where(LLMSignal.created_at >= since_24h)
        )
    ).one()

    stats = (
        await db.execute(
            select(
                func.count(Trade.id).label("total"),
                func.sum(Trade.pnl_usd).label("total_pnl"),
                func.count(Trade.id).filter(Trade.pnl_usd > 0).label("wins"),
            ).where(Trade.status != "OPEN")
        )
    ).one()
    total_trades = stats.total or 0
    total_pnl = stats.total_pnl or 0.0
    win_rate = (stats.wins / total_trades * 100) if total_trades > 0 else 0.0

    heartbeat_age = None
    heartbeat_ok = False
    if bot_state and bot_state.last_heartbeat:
        heartbeat_age = int(
            (now - bot_state.last_heartbeat.replace(tzinfo=timezone.utc)).total_seconds()
        )
        heartbeat_ok = heartbeat_age < 300

    scheduler = getattr(request.app.state, "scheduler", None)
    jobs = scheduler.get_job_status() if scheduler else []
    exchange = getattr(request.app.state, "exchange", None)
    market_universe = getattr(request.app.state, "market_universe", None)
    position_sync = (
        await build_position_sync_snapshot(db, exchange, runtime_settings)
        if exchange is not None
        else {
            "db_symbols": [],
            "exchange_symbols": [],
            "missing_in_db": [],
            "missing_on_exchange": [],
            "is_synced": True,
        }
    )
    balance_usdt = runtime_settings.DRY_RUN_BALANCE
    universe_candidates: list[dict[str, object]] = []
    if exchange is not None and bot_state is not None:
        try:
            balance = await exchange.get_balance(
                mode=bot_state.mode,
                dry_run_balance=runtime_settings.DRY_RUN_BALANCE,
                use_testnet=runtime_settings.BYBIT_TESTNET,
            )
            balance_usdt = float(balance.get("USDT", runtime_settings.DRY_RUN_BALANCE))
        except Exception:
            balance_usdt = runtime_settings.DRY_RUN_BALANCE
    if market_universe is not None and bot_state is not None:
        try:
            selected = await market_universe.select_pairs(runtime_settings, bot_state.mode, balance_usdt)
            universe_candidates = [
                {
                    "rank": index + 1,
                    "symbol": item.symbol,
                    "score": round(float(item.score), 2),
                    "change_pct": round(float(item.change_pct), 2),
                    "spread_pct": round(float(item.spread_pct), 4),
                    "execution_headroom": round(float(item.execution_headroom), 2),
                    "volume_usd_m": round(float(item.volume_usd) / 1_000_000, 1),
                    "reason": _universe_reason(item),
                }
                for index, item in enumerate(selected[:8])
            ]
        except Exception:
            universe_candidates = []
    effective_max_positions = (
        runtime_settings.LIVE_MAX_OPEN_POSITIONS
        if bot_state and bot_state.mode == "LIVE"
        else runtime_settings.MAX_OPEN_POSITIONS
    )
    open_slots = max(int(effective_max_positions) - len(positions), 0)
    reject_summary, recent_rejects = _build_reject_summary(recent_decisions)
    llm_budget_used_pct = 0.0
    if float(runtime_settings.LLM_MAX_DAILY_COST_USD or 0.0) > 0:
        llm_budget_used_pct = min(
            100.0,
            (estimate_deepseek_cost_usd(int(llm_last_24h[0] or 0), int(llm_last_24h[1] or 0))
             / float(runtime_settings.LLM_MAX_DAILY_COST_USD)) * 100.0,
        )

    return templates.TemplateResponse(
        "dashboard/index.html",
        {
            "request": request,
            "username": username,
            "runtime_settings": runtime_settings,
            "bot_state": bot_state,
            "signals": signals,
            "positions": positions,
            "errors": errors,
            "events": events,
            "latest_signal": latest_signal,
            "latest_decision": latest_decision,
            "latest_order": latest_order,
            "latest_trade": latest_trade,
            "llm_prompt_tokens_total": int(llm_totals[0] or 0),
            "llm_completion_tokens_total": int(llm_totals[1] or 0),
            "llm_calls_total": int(llm_totals[2] or 0),
            "llm_cost_total_usd": estimate_deepseek_cost_usd(
                int(llm_totals[0] or 0), int(llm_totals[1] or 0)
            ),
            "llm_prompt_tokens_24h": int(llm_last_24h[0] or 0),
            "llm_completion_tokens_24h": int(llm_last_24h[1] or 0),
            "llm_calls_24h": int(llm_last_24h[2] or 0),
            "llm_cost_24h_usd": estimate_deepseek_cost_usd(
                int(llm_last_24h[0] or 0), int(llm_last_24h[1] or 0)
            ),
            "llm_budget_used_pct": round(llm_budget_used_pct, 1),
            "direction_label": direction_label,
            "decision_action_label": decision_action_label,
            "order_status_label": order_status_label,
            "humanize_reason": humanize_reason,
            "translate_llm_text": translate_llm_text,
            "translate_llm_factors": translate_llm_factors,
            "jobs": jobs,
            "total_trades": total_trades,
            "total_pnl": total_pnl,
            "win_rate": win_rate,
            "heartbeat_ok": heartbeat_ok,
            "heartbeat_age": heartbeat_age,
            "position_sync": position_sync,
            "balance_usdt": balance_usdt,
            "effective_max_positions": effective_max_positions,
            "open_slots": open_slots,
            "universe_candidates": universe_candidates,
            "reject_summary": reject_summary,
            "recent_rejects": recent_rejects,
        },
    )


@router.get("/dashboard/settings", response_class=HTMLResponse)
async def settings_page(request: Request, db: AsyncSession = Depends(get_db)):
    redirect = require_auth(request)
    if redirect:
        return redirect

    settings_rows = await get_serialized_settings(db)
    grouped: dict[str, list[dict]] = {}
    for row in settings_rows:
        grouped.setdefault(row["section"], []).append(row)

    return templates.TemplateResponse(
        "dashboard/settings.html",
        {
            "request": request,
            "username": get_session_username(request),
            "sections": grouped,
            "bot_state": await db.get(BotState, 1),
        },
    )


@router.post("/dashboard/settings")
async def save_settings(request: Request, db: AsyncSession = Depends(get_db)):
    redirect = require_auth(request)
    if redirect:
        return redirect

    form = await request.form()
    actor = f"web:{get_session_username(request)}"
    changed_keys: list[str] = []

    for field in EDITABLE_SETTINGS:
        submitted = str(form.get(field.key, "")).strip()
        reset_requested = form.get(f"reset_{field.key}") == "1"
        if reset_requested:
            await delete_override(db, field.key)
            changed_keys.append(field.key)
            continue
        if not submitted:
            continue
        try:
            normalized_value = validate_override_value(await get_runtime_settings(db), field.key, submitted)
        except ValueError as exc:
            settings_rows = await get_serialized_settings(db)
            grouped: dict[str, list[dict]] = {}
            for row in settings_rows:
                grouped.setdefault(row["section"], []).append(row)
            return templates.TemplateResponse(
                "dashboard/settings.html",
                {
                    "request": request,
                    "username": get_session_username(request),
                    "sections": grouped,
                    "bot_state": await db.get(BotState, 1),
                    "error": f"{field.label}: {exc}",
                },
                status_code=400,
            )
        await set_override(db, field.key, normalized_value, set_by=actor, description=field.description)
        changed_keys.append(field.key)

    await _log_event(
        db,
        EventType.CONFIG_RELOADED,
        actor,
        description="Обновлены runtime-настройки через веб-панель.",
        context={"keys": changed_keys},
    )
    await db.commit()

    if any(key in SCHEDULER_RELOAD_KEYS for key in changed_keys):
        runtime_settings = await get_runtime_settings(db)
        scheduler = getattr(request.app.state, "scheduler", None)
        market_universe = getattr(request.app.state, "market_universe", None)
        if market_universe and runtime_settings.AUTO_PAIR_SELECTION:
            runtime_settings, _ = await market_universe.refresh_runtime_pairs(
                db,
                actor=actor,
            )
        if scheduler:
            scheduler.reload_trading_jobs(runtime_settings)

    return RedirectResponse("/web/dashboard/settings?saved=1", status_code=303)


@router.post("/control/pause")
async def control_pause(request: Request, db: AsyncSession = Depends(get_db)):
    return await _change_bot_state(request, db, action="pause")


@router.post("/control/resume")
async def control_resume(request: Request, db: AsyncSession = Depends(get_db)):
    return await _change_bot_state(request, db, action="resume")


@router.post("/control/safe-mode")
async def control_safe_mode(request: Request, db: AsyncSession = Depends(get_db)):
    return await _change_bot_state(request, db, action="safe_mode")


@router.post("/control/safe-mode-disable")
async def control_safe_mode_disable(request: Request, db: AsyncSession = Depends(get_db)):
    return await _change_bot_state(request, db, action="safe_mode_disable")


@router.post("/control/mode")
async def control_mode(request: Request, db: AsyncSession = Depends(get_db)):
    redirect = require_auth(request)
    if redirect:
        raise HTTPException(status_code=401, detail="Требуется авторизация")

    payload = await request.json()
    mode = str(payload.get("mode", "")).upper().strip()
    if mode not in {"DRY_RUN", "PAPER", "LIVE"}:
        raise HTTPException(status_code=400, detail="Недопустимый режим")

    runtime_settings = await get_runtime_settings(db)
    if mode == "LIVE" and runtime_settings.BYBIT_TESTNET:
        raise HTTPException(
            status_code=400,
            detail="Нельзя включить LIVE, пока включён BYBIT_TESTNET=true.",
        )

    bot_state = await _ensure_bot_state(db)
    old_mode = bot_state.mode
    bot_state.mode = mode
    actor = f"web:{get_session_username(request)}"
    await _log_event(
        db,
        EventType.MODE_CHANGED,
        actor,
        description=f"Режим изменён: {old_mode} -> {mode}",
        context={"old_mode": old_mode, "new_mode": mode},
    )
    if old_mode == "LIVE" and mode != "LIVE":
        await _log_event(db, EventType.LIVE_DISABLED, actor, description=f"LIVE выключен, новый режим: {mode}")
    await db.commit()
    return JSONResponse({"status": "ok", "mode": mode})


@router.get("/control/status")
async def control_status(request: Request, db: AsyncSession = Depends(get_db)):
    redirect = require_auth(request)
    if redirect:
        raise HTTPException(status_code=401, detail="Требуется авторизация")

    bot_state = await _ensure_bot_state(db)
    now = datetime.now(timezone.utc)
    heartbeat_age = int(
        (now - bot_state.last_heartbeat.replace(tzinfo=timezone.utc)).total_seconds()
    )
    return JSONResponse(
        {
            "mode": bot_state.mode,
            "is_paused": bot_state.is_paused,
            "is_safe_mode": bot_state.is_safe_mode,
            "daily_trade_count": bot_state.daily_trade_count,
            "daily_loss_usd": bot_state.daily_loss_usd,
            "last_heartbeat": bot_state.last_heartbeat.isoformat(),
            "heartbeat_age_seconds": heartbeat_age,
            "last_pipeline_run": bot_state.last_pipeline_run.isoformat()
            if bot_state.last_pipeline_run
            else None,
        }
    )


async def _change_bot_state(request: Request, db: AsyncSession, action: str) -> JSONResponse:
    redirect = require_auth(request)
    if redirect:
        raise HTTPException(status_code=401, detail="Требуется авторизация")

    bot_state = await _ensure_bot_state(db)
    actor = f"web:{get_session_username(request)}"

    if action == "pause":
        bot_state.is_paused = True
        event_type = EventType.PAUSED
        message = "Торговля поставлена на паузу."
    elif action == "resume":
        bot_state.is_paused = False
        event_type = EventType.RESUMED
        message = "Торговля возобновлена."
    elif action == "safe_mode":
        bot_state.is_safe_mode = True
        event_type = EventType.SAFE_MODE_ENABLED
        message = "Безопасный режим включён."
    elif action == "safe_mode_disable":
        bot_state.is_safe_mode = False
        event_type = EventType.CONFIG_RELOADED
        message = "Безопасный режим выключен."
    else:
        raise HTTPException(status_code=400, detail="Неизвестное действие")

    await _log_event(db, event_type, actor, description=message)
    await db.commit()
    return JSONResponse({"status": "ok", "message": message})


@router.get("/dashboard/signals", response_class=HTMLResponse)
async def signals_page(request: Request, db: AsyncSession = Depends(get_db)):
    redirect = require_auth(request)
    if redirect:
        return redirect

    signals = (
        await db.execute(select(LLMSignal).order_by(desc(LLMSignal.created_at)).limit(50))
    ).scalars().all()
    return templates.TemplateResponse(
        "dashboard/signals.html",
        {
            "request": request,
            "signals": signals,
            "username": get_session_username(request),
            "direction_label": direction_label,
            "translate_llm_text": translate_llm_text,
            "translate_llm_factors": translate_llm_factors,
        },
    )


@router.get("/dashboard/decision-flow", response_class=HTMLResponse)
async def decision_flow_page(request: Request, db: AsyncSession = Depends(get_db)):
    redirect = require_auth(request)
    if redirect:
        return redirect

    signals = (
        await db.execute(select(LLMSignal).order_by(desc(LLMSignal.created_at)).limit(20))
    ).scalars().all()
    if not signals:
        return templates.TemplateResponse(
            "dashboard/decision_flow.html",
            {
                "request": request,
                "username": get_session_username(request),
                "chains": [],
                "direction_label": direction_label,
                "decision_action_label": decision_action_label,
                "order_status_label": order_status_label,
                "humanize_reason": humanize_reason,
                "translate_llm_text": translate_llm_text,
                "translate_llm_factors": translate_llm_factors,
                "risk_check_label": risk_check_label,
            },
        )

    snapshot_ids = [signal.snapshot_id for signal in signals]
    signal_ids = [signal.id for signal in signals]

    snapshots = (
        await db.execute(select(MarketSnapshot).where(MarketSnapshot.id.in_(snapshot_ids)))
    ).scalars().all()
    decisions = (
        await db.execute(select(TradeDecision).where(TradeDecision.signal_id.in_(signal_ids)))
    ).scalars().all()
    decision_ids = [decision.id for decision in decisions]
    orders = (
        await db.execute(select(Order).where(Order.decision_id.in_(decision_ids)))
    ).scalars().all() if decision_ids else []

    snapshot_by_id = {snapshot.id: snapshot for snapshot in snapshots}
    decision_by_signal_id = {decision.signal_id: decision for decision in decisions}
    order_by_decision_id = {order.decision_id: order for order in orders}

    chains = []
    for signal in signals:
        snapshot = snapshot_by_id.get(signal.snapshot_id)
        decision = decision_by_signal_id.get(signal.id)
        order = order_by_decision_id.get(decision.id) if decision else None
        chains.append(
            {
                "signal": signal,
                "snapshot": snapshot,
                "decision": decision,
                "order": order,
            }
        )

    return templates.TemplateResponse(
        "dashboard/decision_flow.html",
        {
            "request": request,
            "username": get_session_username(request),
            "chains": chains,
            "direction_label": direction_label,
            "decision_action_label": decision_action_label,
            "order_status_label": order_status_label,
            "humanize_reason": humanize_reason,
            "translate_llm_text": translate_llm_text,
            "translate_llm_factors": translate_llm_factors,
            "risk_check_label": risk_check_label,
        },
    )


@router.get("/dashboard/trades", response_class=HTMLResponse)
async def trades_page(request: Request, db: AsyncSession = Depends(get_db)):
    redirect = require_auth(request)
    if redirect:
        return redirect

    trades = (
        await db.execute(select(Trade).order_by(desc(Trade.opened_at)).limit(50))
    ).scalars().all()
    return templates.TemplateResponse(
        "dashboard/trades.html",
        {"request": request, "trades": trades, "username": get_session_username(request)},
    )


@router.get("/dashboard/analytics", response_class=HTMLResponse)
async def analytics_page(request: Request, db: AsyncSession = Depends(get_db)):
    redirect = require_auth(request)
    if redirect:
        return redirect

    runtime_settings = await get_runtime_settings(db)
    rows = (
        await db.execute(
            select(Trade, TradeDecision, LLMSignal, MarketSnapshot)
            .join(Order, Order.id == Trade.entry_order_id)
            .join(TradeDecision, TradeDecision.id == Order.decision_id)
            .join(LLMSignal, LLMSignal.id == TradeDecision.signal_id)
            .join(MarketSnapshot, MarketSnapshot.id == LLMSignal.snapshot_id)
            .where(Trade.status != "OPEN")
            .order_by(desc(Trade.closed_at), desc(Trade.created_at))
            .limit(500)
        )
    ).all()

    analytics = _build_analytics_groups(rows)
    setup_score_calibration = _build_setup_score_calibration(analytics, runtime_settings)
    setup_score_status = _build_setup_score_status(setup_score_calibration)
    total_closed = len(rows)
    total_pnl = round(sum(float((trade.pnl_usd or 0.0)) for trade, _, _, _ in rows), 4)
    wins = sum(1 for trade, _, _, _ in rows if (trade.pnl_usd or 0.0) > 0)
    losses = sum(1 for trade, _, _, _ in rows if (trade.pnl_usd or 0.0) < 0)
    win_rate = round((wins / total_closed * 100), 2) if total_closed else 0.0

    return templates.TemplateResponse(
        "dashboard/analytics.html",
        {
            "request": request,
            "username": get_session_username(request),
            "analytics": analytics,
            "total_closed": total_closed,
            "total_pnl": total_pnl,
            "wins": wins,
            "losses": losses,
            "win_rate": win_rate,
            "setup_score_weights": _build_setup_score_weights(runtime_settings),
            "setup_score_calibration": setup_score_calibration,
            "setup_score_status": setup_score_status,
        },
    )


@router.get("/dashboard/diagnostics", response_class=HTMLResponse)
async def diagnostics_page(request: Request, db: AsyncSession = Depends(get_db)):
    redirect = require_auth(request)
    if redirect:
        return redirect

    closed_rows = (
        await db.execute(
            select(Trade, TradeDecision, LLMSignal, MarketSnapshot)
            .join(Order, Order.id == Trade.entry_order_id)
            .join(TradeDecision, TradeDecision.id == Order.decision_id)
            .join(LLMSignal, LLMSignal.id == TradeDecision.signal_id)
            .join(MarketSnapshot, MarketSnapshot.id == LLMSignal.snapshot_id)
            .where(Trade.status != "OPEN")
            .order_by(desc(Trade.closed_at), desc(Trade.created_at))
            .limit(500)
        )
    ).all()
    recent_decisions = (
        await db.execute(select(TradeDecision).order_by(desc(TradeDecision.created_at)).limit(200))
    ).scalars().all()
    recent_signals = (
        await db.execute(select(LLMSignal).order_by(desc(LLMSignal.created_at)).limit(300))
    ).scalars().all()
    recent_review_rows = (
        await db.execute(
            select(PositionReviewEvent, Trade)
            .join(Trade, Trade.id == PositionReviewEvent.trade_id)
            .order_by(desc(PositionReviewEvent.created_at))
            .limit(400)
        )
    ).all()
    signal_ids = [signal.id for _, _, signal, _ in closed_rows if signal is not None]
    recent_shadow = []
    if signal_ids:
        recent_shadow = (
            await db.execute(
                select(ShadowDecision)
                .where(ShadowDecision.signal_id.in_(signal_ids))
                .order_by(desc(ShadowDecision.created_at))
            )
        ).scalars().all()

    trades = [trade for trade, _, _, _ in closed_rows]
    headline_metrics = _trade_metrics(trades)
    by_side = _group_trade_metrics(closed_rows, lambda trade, *_: trade.side)
    by_symbol = _group_trade_metrics(closed_rows, lambda trade, *_: trade.symbol)
    by_regime = _group_trade_metrics(closed_rows, lambda trade, decision, signal, snapshot: _market_regime(snapshot))
    signal_stats = _signal_diagnostics(recent_signals)
    review_style_summary, review_action_summary, recent_reviews = _position_review_summary(recent_review_rows)
    review_style_recommendation = _position_review_recommendation(review_style_summary)
    lost_opportunities = _lost_opportunities(recent_decisions)
    reject_summary, recent_rejects = _build_reject_summary(recent_decisions)
    profile_matrix = _profile_matrix(closed_rows)
    shadow_attribution, shadow_recommendation = _shadow_attribution(closed_rows, recent_shadow)

    return templates.TemplateResponse(
        "dashboard/diagnostics.html",
        {
            "request": request,
            "username": get_session_username(request),
            "headline_metrics": headline_metrics,
            "by_side": by_side,
            "by_symbol": by_symbol[:10],
            "by_regime": by_regime,
            "signal_stats": signal_stats,
            "review_style_summary": review_style_summary,
            "review_style_recommendation": review_style_recommendation,
            "review_action_summary": review_action_summary,
            "recent_reviews": recent_reviews,
            "lost_opportunities": lost_opportunities,
            "reject_summary": reject_summary,
            "recent_rejects": recent_rejects,
            "profile_matrix": profile_matrix,
            "shadow_profiles": _shadow_profile_summary(recent_shadow),
            "shadow_attribution": shadow_attribution,
            "shadow_recommendation": shadow_recommendation,
        },
    )


@router.get("/dashboard/positions", response_class=HTMLResponse)
async def positions_page(request: Request, db: AsyncSession = Depends(get_db)):
    redirect = require_auth(request)
    if redirect:
        return redirect

    positions = (
        await db.execute(select(Position).order_by(desc(Position.created_at)).limit(50))
    ).scalars().all()
    return templates.TemplateResponse(
        "dashboard/positions.html",
        {"request": request, "positions": positions, "username": get_session_username(request)},
    )


@router.get("/dashboard/errors", response_class=HTMLResponse)
async def errors_page(request: Request, db: AsyncSession = Depends(get_db)):
    redirect = require_auth(request)
    if redirect:
        return redirect

    errors = (
        await db.execute(select(ErrorLog).order_by(desc(ErrorLog.created_at)).limit(100))
    ).scalars().all()
    return templates.TemplateResponse(
        "dashboard/errors.html",
        {"request": request, "errors": errors, "username": get_session_username(request)},
    )
