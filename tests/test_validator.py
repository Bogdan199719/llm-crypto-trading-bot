from app.services.validator import Validator
from app.utils.enums import Direction


def test_validator_normalizes_trade_plan(settings):
    validator = Validator()

    is_valid, error, normalized = validator.validate(
        {
            "parsed": {
                "direction": Direction.SELL.value,
                "confidence": 0.72,
                "reasoning": "ok",
                "key_factors": ["a"],
                "trade_plan": {
                    "entry_type": "limit",
                    "entry_price": 101.25,
                    "stop_loss": 102.4,
                    "take_profit": 98.6,
                    "time_in_force": "gtc",
                    "cancel_if_not_filled_minutes": 15,
                },
            }
        },
        settings,
    )

    assert is_valid is True
    assert error is None
    assert normalized["trade_plan"]["entry_type"] == "LIMIT"
    assert normalized["trade_plan"]["entry_price"] == 101.25
    assert normalized["trade_plan"]["time_in_force"] == "GTC"
