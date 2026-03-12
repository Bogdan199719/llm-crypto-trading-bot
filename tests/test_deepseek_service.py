from types import SimpleNamespace
import json

import pytest

from app.services.deepseek_service import DeepSeekService


def _make_service() -> DeepSeekService:
    service = DeepSeekService.__new__(DeepSeekService)
    service._settings = SimpleNamespace(
        DEEPSEEK_MODEL="deepseek-chat",
        DEEPSEEK_MAX_TOKENS=256,
        DEEPSEEK_TEMPERATURE=0.3,
    )
    service._client = None
    return service


def _response(content: str, prompt_tokens: int = 10, completion_tokens: int = 5):
    return SimpleNamespace(
        choices=[SimpleNamespace(message=SimpleNamespace(content=content))],
        usage=SimpleNamespace(prompt_tokens=prompt_tokens, completion_tokens=completion_tokens),
    )


def test_parse_json_content_extracts_object_from_code_fence():
    parsed = DeepSeekService._parse_json_content(
        "```json\n{\"direction\":\"SELL\",\"confidence\":0.66}\n```"
    )

    assert parsed["direction"] == "SELL"
    assert parsed["confidence"] == 0.66


def test_parse_json_content_repairs_truncated_object():
    parsed = DeepSeekService._parse_json_content(
        '{"direction":"HOLD","confidence":0.55,"reasoning":"broken'
    )

    assert parsed["direction"] == "HOLD"
    assert parsed["confidence"] == 0.55


@pytest.mark.asyncio
async def test_run_prompt_retries_invalid_json_before_succeeding():
    service = _make_service()
    calls = []

    async def fake_create_completion(messages, max_tokens=None):
        calls.append((messages, max_tokens))
        if len(calls) == 1:
            return _response('{"direction":"SELL","confidence":0.66,"reasoning":"bad')
        return _response('{"direction":"SELL","confidence":0.66,"reasoning":"ok","key_factors":["a"]}')

    service._create_completion = fake_create_completion

    result = await service._run_prompt("prompt", {"symbol": "BTCUSDT"}, stage="final")

    assert result["parsed"]["direction"] == "SELL"
    assert result["parsed"]["reasoning"] == "bad"
    assert result["prompt_tokens"] == 10
    assert len(calls) == 1


@pytest.mark.asyncio
async def test_run_prompt_repairs_invalid_json_after_failed_retry():
    service = _make_service()
    calls = []

    async def fake_create_completion(messages, max_tokens=None):
        calls.append((messages, max_tokens))
        if len(calls) == 1:
            return _response('{"direction":"HOLD","confidence":0.55,"reasoning":')
        return _response('{"direction":"HOLD","confidence":0.55,"reasoning":"fixed","key_factors":["repair"]}')

    async def fake_repair_json_response(raw_content):
        return (
            {"direction": "HOLD", "confidence": 0.55, "reasoning": "fixed", "key_factors": ["repair"]},
            '{"direction":"HOLD","confidence":0.55,"reasoning":"fixed","key_factors":["repair"]}',
            10,
            5,
        )

    service._create_completion = fake_create_completion
    service._parse_json_content = lambda raw: (_ for _ in ()).throw(json.JSONDecodeError("bad", raw, 0))
    service._repair_json_response = fake_repair_json_response

    result = await service._run_prompt("prompt", {"symbol": "ETHUSDT"}, stage="entry")

    assert result["parsed"]["direction"] == "HOLD"
    assert result["parsed"]["reasoning"] == "fixed"
    assert len(calls) == 2


@pytest.mark.asyncio
async def test_run_prompt_salvages_json_like_response_without_retry():
    service = _make_service()
    calls = []

    async def fake_create_completion(messages, max_tokens=None):
        calls.append((messages, max_tokens))
        return _response(
            '{"direction":"SELL" "confidence":0.66,"reasoning":"ok","key_factors":["a","b"]}'
        )

    service._create_completion = fake_create_completion

    result = await service._run_prompt("prompt", {"symbol": "BTCUSDT"}, stage="final")

    assert result["parsed"]["direction"] == "SELL"
    assert result["parsed"]["confidence"] == 0.66
    assert result["parsed"]["reasoning"] == "ok"
    assert len(calls) == 1
