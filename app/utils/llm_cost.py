DEEPSEEK_CHAT_INPUT_COST_PER_1M = 0.28
DEEPSEEK_CHAT_OUTPUT_COST_PER_1M = 0.42


def estimate_deepseek_cost_usd(prompt_tokens: int, completion_tokens: int) -> float:
    input_cost = (prompt_tokens / 1_000_000) * DEEPSEEK_CHAT_INPUT_COST_PER_1M
    output_cost = (completion_tokens / 1_000_000) * DEEPSEEK_CHAT_OUTPUT_COST_PER_1M
    return round(input_cost + output_cost, 6)
