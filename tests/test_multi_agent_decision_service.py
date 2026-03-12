import pytest

from app.services.multi_agent_decision_service import MultiAgentDecisionService
from app.utils.enums import Direction


class StubDeepSeek:
    def __init__(self):
        self.calls = []

    async def _run_prompt(self, _prompt, _payload, stage="single_agent"):
        self.calls.append(stage)
        if stage == "regime":
            return {"parsed": {"bias": "bearish", "confidence": 0.8}, "prompt_tokens": 1, "completion_tokens": 1, "latency_ms": 1}
        if stage == "entry":
            return {
                "parsed": {
                    "direction": Direction.SELL.value,
                    "confidence": 0.66,
                    "reasoning": "short",
                    "key_factors": ["trend", "htf"],
                },
                "prompt_tokens": 1,
                "completion_tokens": 1,
                "latency_ms": 1,
            }
        if stage == "critic":
            return {
                "parsed": {"allow_trade": True, "risk_flags": ["moderate_crowding"], "confidence_penalty": 0.1},
                "prompt_tokens": 1,
                "completion_tokens": 1,
                "latency_ms": 1,
            }
        if stage == "final":
            return {
                "parsed": {
                    "direction": Direction.SELL.value,
                    "confidence": 0.64,
                    "reasoning": "core",
                    "key_factors": ["trend"],
                },
                "prompt_tokens": 1,
                "completion_tokens": 1,
                "latency_ms": 1,
            }
        raise AssertionError(f"Unexpected stage {stage}")

    async def analyze(self, snapshot):
        self.calls.append("single_agent")
        return {
            "parsed": {
                "direction": Direction.BUY.value,
                "confidence": 0.61,
                "reasoning": f"fallback for {(snapshot.get('meta') or {}).get('symbol')}",
                "key_factors": ["fallback"],
            },
            "raw": '{"mode":"single"}',
            "prompt_tokens": 2,
            "completion_tokens": 1,
            "latency_ms": 2,
        }


def test_direct_actionable_entry_preserves_aligned_signal():
    regime = {"bias": "bearish", "confidence": 0.82}
    entry = {
        "direction": Direction.SELL.value,
        "confidence": 0.66,
        "key_factors": ["HTF bearish", "critic not blocking"],
    }
    critic = {"allow_trade": True, "risk_flags": ["moderate_crowding"], "confidence_penalty": 0.15}

    preserved = MultiAgentDecisionService._direct_actionable_entry(regime, entry, critic)

    assert preserved is not None
    assert preserved["direction"] == Direction.SELL.value
    assert preserved["confidence"] >= 0.64


@pytest.mark.asyncio
async def test_analyze_falls_back_to_single_agent_when_stage_fails():
    class FailingEntryDeepSeek(StubDeepSeek):
        async def _run_prompt(self, _prompt, _payload, stage="single_agent"):
            self.calls.append(stage)
            if stage == "entry":
                raise RuntimeError("entry failed")
            return await super()._run_prompt(_prompt, _payload, stage=stage)

    deepseek = FailingEntryDeepSeek()
    service = MultiAgentDecisionService(deepseek)

    result = await service.analyze({"meta": {"symbol": "BTCUSDT"}})

    assert result["parsed"]["direction"] == Direction.BUY.value
    assert result["raw"]["mode"] == "single_agent_fallback"
    assert result["raw"]["failed_stage"] == "entry"
    assert "single_agent" in deepseek.calls
