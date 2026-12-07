from decimal import Decimal

import pytest

from app.llm.pricing import UnknownModelError, cost_usd


def test_haiku_standard_rates() -> None:
    # 1,000 in x $0.10/M + 200 out x $0.50/M = $0.0001 + $0.0001
    assert cost_usd("claude-haiku-5-5", 1_000, 200) == Decimal("0.0002")


def test_cost_is_exact_decimal() -> None:
    cost = cost_usd("claude-haiku-5-5", 3, 7)
    assert isinstance(cost, Decimal)
    assert cost == Decimal("0.0000038")  # (3 x 0.10 + 7 x 0.50) / 1M, no float rounding


def test_haiku_long_prompt_rates_apply_above_threshold() -> None:
    at_threshold = cost_usd("claude-haiku-5-5", 100_000, 0)
    above = cost_usd("claude-haiku-5-5", 100_001, 1_000)

    assert at_threshold == Decimal("0.01")  # 100k x $0.10/M, still standard
    assert above == (100_001 * Decimal("0.50") + 1_000 * Decimal("2.50")) / 1_000_000


def test_cached_tokens_count_toward_long_prompt_threshold() -> None:
    cost = cost_usd("claude-haiku-5-5", 10_000, 0, cache_read_tokens=95_000)
    assert cost == (10_000 * Decimal("0.50") + 95_000 * Decimal("0.05")) / 1_000_000


def test_cache_writes_use_input_multipliers() -> None:
    cost = cost_usd(
        "claude-sonnet-5-5",
        0,
        0,
        cache_write_5m_tokens=1_000_000,
        cache_write_1h_tokens=1_000_000,
    )
    assert cost == Decimal("2") * Decimal("1.25") + Decimal("2") * Decimal("2")


def test_sonnet_has_no_long_prompt_tier() -> None:
    assert cost_usd("claude-sonnet-5-5", 500_000, 0) == Decimal("1")


def test_unknown_model_raises() -> None:
    with pytest.raises(UnknownModelError):
        cost_usd("claude-unknown", 1, 1)
