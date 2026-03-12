import asyncio

from app.services.position_review_service import PositionReviewService


class _DummyDeepSeek:
    async def _run_prompt(self, system_prompt: str, payload: dict, stage: str = "position_review") -> dict:
        return {
            "parsed": {
                "action": "REDUCE",
                "management_style": "AGGRESSIVE",
                "confidence": 0.81,
                "reasoning": "Часть прибыли можно зафиксировать.",
                "suggested_stop_loss": 101.25,
                "reduce_fraction": 0.3,
            },
            "raw": "{}",
            "prompt_tokens": 1,
            "completion_tokens": 1,
            "latency_ms": 1,
        }


def test_position_review_normalizes_action():
    svc = PositionReviewService(_DummyDeepSeek())
    result = asyncio.run(svc.review({"position": {"symbol": "BTCUSDT"}}))

    assert result["parsed"]["action"] == "REDUCE"
    assert result["parsed"]["management_style"] == "AGGRESSIVE"
    assert result["parsed"]["confidence"] == 0.81
    assert result["parsed"]["suggested_stop_loss"] == 101.25
    assert result["parsed"]["reduce_fraction"] == 0.3
