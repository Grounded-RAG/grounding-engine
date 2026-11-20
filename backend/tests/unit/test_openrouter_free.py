"""Free-only requests must fail closed without any paid routing or fallback."""

import io
import json
from types import SimpleNamespace

import pytest

from app.core.openai_generator import (
    OpenAICompatibleGenerationError,
    generate_openai_compatible_draft,
)
from app.pipeline.contracts import EvidencePackage

MODEL = "nvidia/nemotron-3-ultra-550b-a55b:free"


def settings(monkeypatch, model=MODEL, url="https://openrouter.ai/api/v1"):
    monkeypatch.setattr(
        "app.core.openai_generator.get_settings",
        lambda: SimpleNamespace(
            openrouter_free_only=True,
            openai_api_key="synthetic-test-key",
            openai_model=model,
            openai_base_url=url,
            openai_timeout_seconds=10,
            provider_max_retries=1,
            provider_retry_backoff_ms=0,
        ),
    )


def response(cost):
    return io.BytesIO(
        json.dumps(
            {
                "usage": {"cost": cost},
                "choices": [
                    {
                        "message": {
                            "content": json.dumps(
                                {
                                    "answer_text": "I could not find the answer in the provided context.",
                                    "cited_evidence_ids": [],
                                    "citation_snippets": {},
                                }
                            )
                        }
                    }
                ],
            }
        ).encode()
    )


@pytest.mark.asyncio
async def test_free_only_route_pins_zero_prices_and_disables_fallbacks(monkeypatch):
    settings(monkeypatch)
    requests = []

    def opener(request, **kwargs):
        requests.append(json.loads(request.data))
        return response(0)

    monkeypatch.setattr("urllib.request.urlopen", opener)
    await generate_openai_compatible_draft(
        query_text="What is the salary? nora@example.test +12025550123",
        evidence_package=EvidencePackage([], [], []),
    )
    assert requests[0]["model"] == MODEL
    assert requests[0]["provider"] == {
        "max_price": {"prompt": 0, "completion": 0, "request": 0},
        "allow_fallbacks": False,
    }
    assert requests[0]["max_tokens"] == 4096
    assert "nora@example.test" not in json.dumps(requests[0])
    assert "+12025550123" not in json.dumps(requests[0])


@pytest.mark.asyncio
@pytest.mark.parametrize(
    "model,url",
    [
        ("paid/model", "https://openrouter.ai/api/v1"),
        (MODEL, "https://other-provider.example/v1"),
    ],
)
async def test_free_only_refuses_other_routes_before_network(monkeypatch, model, url):
    settings(monkeypatch, model, url)

    def forbidden(*args, **kwargs):
        pytest.fail("Disallowed model or destination reached the network")

    monkeypatch.setattr("urllib.request.urlopen", forbidden)
    with pytest.raises(OpenAICompatibleGenerationError, match="free-only"):
        await generate_openai_compatible_draft(
            query_text="Test", evidence_package=EvidencePackage([], [], [])
        )


@pytest.mark.asyncio
@pytest.mark.parametrize("cost", [None, 0.01, "invalid"])
async def test_free_only_rejects_missing_or_nonzero_reported_cost(monkeypatch, cost):
    settings(monkeypatch)
    monkeypatch.setattr(
        "urllib.request.urlopen", lambda *args, **kwargs: response(cost)
    )
    with pytest.raises(OpenAICompatibleGenerationError, match="cost"):
        await generate_openai_compatible_draft(
            query_text="Test", evidence_package=EvidencePackage([], [], [])
        )


def test_prompt_supplies_application_date_without_assigning_a_source_date():
    from datetime import date
    from app.core.openai_generator import _build_system_prompt

    prompt = _build_system_prompt(as_of_date=date(2026, 11, 19))
    assert "Application date (UTC): 2026-11-19" in prompt
    assert "never as a document or event date" in prompt
    assert "Do not infer the document's reference date" in prompt
