import json
from decimal import Decimal
from pathlib import Path
from typing import Any

import httpx2
import pytest
from anthropic import AsyncAnthropic, DefaultAsyncHttpxClient
from pydantic import ValidationError

from app.extraction import (
    EXTRACTION_TOOL,
    PROMPT_VERSION,
    SYSTEM_PROMPT,
    TOOL_NAME,
    ExtractionError,
    JobExtraction,
    build_user_message,
    extract_one,
)
from app.sources.arbeitnow import ArbeitnowPage
from app.utils.text import html_to_text

MODEL = "claude-haiku-5-5"
FIXTURE = Path(__file__).parent / "fixtures" / "arbeitnow_page.json"

VALID_INPUT: dict[str, Any] = {
    "seniority": "senior",
    "role_type": "backend",
    "min_years_experience": 5,
    "required_skills": ["Python", "PostgreSQL"],
    "nice_to_have_skills": ["Kubernetes"],
    "spoken_languages": ["English", "German B2"],
    "work_mode": "hybrid",
    "salary": {"min_amount": 70000, "max_amount": 85000, "currency": "EUR", "period": "year"},
}


def message_json(
    content: list[dict[str, Any]],
    *,
    stop_reason: str = "tool_use",
    usage: dict[str, Any] | None = None,
    **extra: Any,
) -> dict[str, Any]:
    return {
        "id": "msg_test",
        "type": "message",
        "role": "assistant",
        "model": MODEL,
        "content": content,
        "stop_reason": stop_reason,
        "stop_sequence": None,
        "usage": usage or {"input_tokens": 1_000, "output_tokens": 200},
        **extra,
    }


def tool_use(tool_input: dict[str, Any]) -> dict[str, Any]:
    return {"type": "tool_use", "id": "toolu_1", "name": TOOL_NAME, "input": tool_input}


def fake_client(body: dict[str, Any], seen: list[httpx2.Request] | None = None) -> AsyncAnthropic:
    """AsyncAnthropic whose HTTP transport answers every request with `body`."""

    def handler(request: httpx2.Request) -> httpx2.Response:
        if seen is not None:
            seen.append(request)
        return httpx2.Response(200, json=body, headers={"request-id": "req_test"})

    return AsyncAnthropic(
        api_key="test-key",
        max_retries=0,
        http_client=DefaultAsyncHttpxClient(transport=httpx2.MockTransport(handler)),
    )


async def run(body: dict[str, Any], seen: list[httpx2.Request] | None = None) -> Any:
    async with fake_client(body, seen) as client:
        return await extract_one(client, title="Backend Engineer", description="...", model=MODEL)


# ---------- extract_one ----------


async def test_extract_one_returns_validated_extraction_and_cost() -> None:
    result = await run(message_json([tool_use(VALID_INPUT)]))

    assert result.extraction == JobExtraction.model_validate(VALID_INPUT)
    assert result.prompt_version == PROMPT_VERSION
    assert result.call.model == MODEL
    assert result.call.request_id == "req_test"
    assert result.call.input_tokens == 1_000
    assert result.call.output_tokens == 200
    assert result.call.cost_usd == Decimal("0.0002")
    assert result.call.latency_ms >= 0


async def test_extract_one_forces_the_tool_call() -> None:
    seen: list[httpx2.Request] = []
    await run(message_json([tool_use(VALID_INPUT)]), seen)

    body = json.loads(seen[0].content)
    assert body["model"] == MODEL
    assert body["system"] == SYSTEM_PROMPT
    assert body["tools"] == [EXTRACTION_TOOL]
    assert body["tool_choice"] == {"type": "tool", "name": TOOL_NAME}
    assert body["messages"] == [
        {"role": "user", "content": build_user_message("Backend Engineer", "...")}
    ]
    # Haiku 5.5 rejects non-default sampling parameters.
    assert "temperature" not in body


async def test_extract_one_prices_cache_tokens() -> None:
    usage = {
        "input_tokens": 1_000,
        "output_tokens": 200,
        "cache_read_input_tokens": 2_000,
        "cache_creation_input_tokens": 0,
    }
    result = await run(message_json([tool_use(VALID_INPUT)], usage=usage))

    assert result.call.cache_read_tokens == 2_000
    assert result.call.cost_usd == Decimal("0.00022")  # + 2,000 x $0.01/M


async def test_invalid_tool_input_raises_with_cost_attached() -> None:
    bad = {**VALID_INPUT, "seniority": "wizard"}

    with pytest.raises(ExtractionError) as exc_info:
        await run(message_json([tool_use(bad)]))

    assert exc_info.value.reason == "invalid_output"
    assert exc_info.value.call.cost_usd == Decimal("0.0002")


async def test_refusal_raises() -> None:
    body = message_json(
        [],
        stop_reason="refusal",
        stop_details={"type": "refusal", "category": "general_harms", "explanation": None},
    )
    with pytest.raises(ExtractionError) as exc_info:
        await run(body)

    assert exc_info.value.reason == "refusal"
    assert "general_harms" in str(exc_info.value)


async def test_max_tokens_raises() -> None:
    body = message_json([tool_use({"seniority": "senior"})], stop_reason="max_tokens")
    with pytest.raises(ExtractionError) as exc_info:
        await run(body)

    assert exc_info.value.reason == "max_tokens"


async def test_missing_tool_call_raises() -> None:
    body = message_json([{"type": "text", "text": "Sure!"}], stop_reason="end_turn")
    with pytest.raises(ExtractionError) as exc_info:
        await run(body)

    assert exc_info.value.reason == "no_tool_call"


# ---------- JobExtraction validation ----------


def test_skill_lists_are_stripped_and_deduplicated() -> None:
    extraction = JobExtraction.model_validate(
        {
            **VALID_INPUT,
            "required_skills": [" Python ", "python", "", "Docker"],
            "nice_to_have_skills": ["docker", "Go", "Go"],
        }
    )

    assert extraction.required_skills == ["Python", "Docker"]
    assert extraction.nice_to_have_skills == ["Go"]  # Docker is already required


def test_salary_without_amounts_becomes_none() -> None:
    salary = {"min_amount": None, "max_amount": None, "currency": "EUR", "period": "year"}
    extraction = JobExtraction.model_validate({**VALID_INPUT, "salary": salary})

    assert extraction.salary is None


def test_salary_currency_is_normalized() -> None:
    salary = {**VALID_INPUT["salary"], "currency": " eur "}
    extraction = JobExtraction.model_validate({**VALID_INPUT, "salary": salary})

    assert extraction.salary is not None
    assert extraction.salary.currency == "EUR"


@pytest.mark.parametrize(
    "salary",
    [
        {"min_amount": 90000, "max_amount": 80000, "currency": "EUR", "period": "year"},
        {"min_amount": 1, "max_amount": 2, "currency": "€", "period": "year"},
    ],
)
def test_invalid_salary_is_rejected(salary: dict[str, Any]) -> None:
    with pytest.raises(ValidationError):
        JobExtraction.model_validate({**VALID_INPUT, "salary": salary})


def test_unknown_fields_are_rejected() -> None:
    with pytest.raises(ValidationError):
        JobExtraction.model_validate({**VALID_INPUT, "visa": True})


def test_tool_schema_forbids_extra_fields() -> None:
    schema = JobExtraction.model_json_schema()
    assert EXTRACTION_TOOL["input_schema"] == schema
    assert schema["additionalProperties"] is False
    assert set(schema["required"]) == {"seniority", "role_type", "work_mode"}


# ---------- real postings ----------


def test_fixture_postings_become_clean_user_messages() -> None:
    page = ArbeitnowPage.model_validate_json(FIXTURE.read_text())
    assert len(page.data) == 5

    for job in page.data:
        text = html_to_text(job.description)
        message = build_user_message(job.title, text)
        assert message.startswith(f"<job_posting>\n<title>{job.title}</title>\n")
        assert "<p" not in message  # HTML was stripped
        assert text
