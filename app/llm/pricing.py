from dataclasses import dataclass
from decimal import Decimal

PER_MTOK = Decimal(1_000_000)

# Prompt-cache writes are billed as a multiple of the input rate.
CACHE_WRITE_5M_MULTIPLIER = Decimal("1.25")
CACHE_WRITE_1H_MULTIPLIER = Decimal("2")


@dataclass(frozen=True)
class Rates:
    """USD per million tokens."""

    input: Decimal
    output: Decimal
    cache_read: Decimal


@dataclass(frozen=True)
class ModelPrice:
    standard: Rates
    # Some models bill every token of a request at a higher rate once the whole
    # prompt (uncached + cached input) is longer than this many tokens.
    long_prompt_threshold: int | None = None
    long_prompt: Rates | None = None

    def rates_for(self, prompt_tokens: int) -> Rates:
        if (
            self.long_prompt_threshold is not None
            and self.long_prompt is not None
            and prompt_tokens > self.long_prompt_threshold
        ):
            return self.long_prompt
        return self.standard


PRICES: dict[str, ModelPrice] = {
    "claude-haiku-5-5": ModelPrice(
        standard=Rates(input=Decimal("0.10"), output=Decimal("0.50"), cache_read=Decimal("0.01")),
        long_prompt_threshold=100_000,
        long_prompt=Rates(
            input=Decimal("0.50"), output=Decimal("2.50"), cache_read=Decimal("0.05")
        ),
    ),
    "claude-sonnet-5-5": ModelPrice(
        standard=Rates(input=Decimal("2"), output=Decimal("10"), cache_read=Decimal("0.10")),
    ),
}


class UnknownModelError(KeyError):
    """No price is configured for this model, so its cost can't be computed."""


def cost_usd(
    model: str,
    input_tokens: int,
    output_tokens: int,
    *,
    cache_read_tokens: int = 0,
    cache_write_5m_tokens: int = 0,
    cache_write_1h_tokens: int = 0,
) -> Decimal:
    """Exact USD cost of one call. `input_tokens` is the uncached input, as the API reports it."""
    try:
        price = PRICES[model]
    except KeyError:
        raise UnknownModelError(model) from None

    prompt_tokens = input_tokens + cache_read_tokens + cache_write_5m_tokens + cache_write_1h_tokens
    rates = price.rates_for(prompt_tokens)
    total = (
        input_tokens * rates.input
        + output_tokens * rates.output
        + cache_read_tokens * rates.cache_read
        + cache_write_5m_tokens * rates.input * CACHE_WRITE_5M_MULTIPLIER
        + cache_write_1h_tokens * rates.input * CACHE_WRITE_1H_MULTIPLIER
    )
    return total / PER_MTOK
