"""Anthropic / Claude model pricing (USD per million tokens).

These are list prices used to estimate spend from ingested token counts.
Cache prices follow Anthropic's standard ratios:
  - cache_read = 10% of input
  - cache_creation = 125% of input
"""

# USD per 1,000,000 tokens
PRICING = {
    "claude-opus-4-5": {
        "input": 15.00,
        "output": 75.00,
        "cache_read": 1.50,
        "cache_creation": 18.75,
    },
    "claude-opus-4": {
        "input": 15.00,
        "output": 75.00,
        "cache_read": 1.50,
        "cache_creation": 18.75,
    },
    "claude-sonnet-4-5": {
        "input": 3.00,
        "output": 15.00,
        "cache_read": 0.30,
        "cache_creation": 3.75,
    },
    "claude-sonnet-4": {
        "input": 3.00,
        "output": 15.00,
        "cache_read": 0.30,
        "cache_creation": 3.75,
    },
    "claude-haiku-4-5": {
        "input": 1.00,
        "output": 5.00,
        "cache_read": 0.10,
        "cache_creation": 1.25,
    },
}

DEFAULT_PRICE = PRICING["claude-sonnet-4-5"]


def model_family(model: str) -> str:
    m = (model or "").lower()
    if "opus" in m:
        return "Opus"
    if "haiku" in m:
        return "Haiku"
    return "Sonnet"


def compute_cost(
    model: str,
    input_tokens: int = 0,
    output_tokens: int = 0,
    cache_read_tokens: int = 0,
    cache_creation_tokens: int = 0,
) -> float:
    price = PRICING.get(model, DEFAULT_PRICE)
    total = (
        (input_tokens or 0) * price["input"]
        + (output_tokens or 0) * price["output"]
        + (cache_read_tokens or 0) * price["cache_read"]
        + (cache_creation_tokens or 0) * price["cache_creation"]
    )
    return round(total / 1_000_000.0, 6)
