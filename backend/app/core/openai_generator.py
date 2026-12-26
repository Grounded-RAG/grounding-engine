"""OpenAI-compatible grounded generation helpers."""

from __future__ import annotations

import asyncio
import json
import re
import urllib.error
import urllib.request
from decimal import Decimal, InvalidOperation

from app.config import get_settings
from typing import Mapping, Sequence
from app.core.grounded_prompt import (
    GroundedPayloadError,
    GroundedPayload,
    build_system_prompt,
    build_user_prompt,
    parse_payload,
)
from app.pipeline.contracts import EvidencePackage, GroundedAnswerDraft
from app.core.provider_retry import run_with_retries
from app.core.telemetry import get_logger

logger = get_logger("app.openai_generator")


class OpenAICompatibleGenerationError(RuntimeError):
    """Raised when the OpenAI-compatible generation backend cannot return a draft."""


# Compatibility names for callers; both providers use the shared contract.
OpenAICompatibleResult = GroundedPayload
_build_system_prompt = build_system_prompt
_build_user_prompt = build_user_prompt


def _parse_generation_payload(payload: dict[str, object]) -> GroundedPayload:
    try:
        return parse_payload(payload)
    except GroundedPayloadError as exc:
        raise OpenAICompatibleGenerationError(str(exc)) from exc


def _extract_message_content(response_payload: dict[str, object]) -> str:
    """Extract assistant content from the OpenAI-compatible response body."""

    choices = response_payload.get("choices")
    if not isinstance(choices, list) or not choices:
        raise OpenAICompatibleGenerationError("Provider returned no choices.")
    first_choice = choices[0]
    if not isinstance(first_choice, dict):
        raise OpenAICompatibleGenerationError("Provider returned a malformed choice.")
    message = first_choice.get("message")
    if not isinstance(message, dict):
        raise OpenAICompatibleGenerationError("Provider returned no assistant message.")
    content = message.get("content")
    if not isinstance(content, str) or not content.strip():
        raise OpenAICompatibleGenerationError(
            "Provider returned empty message content."
        )
    return content


async def generate_openai_compatible_draft(
    *,
    query_text: str,
    evidence_package: EvidencePackage,
    agent_instructions: str = "",
    conversation_messages: Sequence[Mapping[str, str]] = (),
) -> GroundedAnswerDraft:
    """Generate a grounded draft using an OpenAI-compatible chat-completions API."""

    settings = get_settings()
    if not settings.openai_api_key:
        raise OpenAICompatibleGenerationError("OPENAI_API_KEY is not configured.")

    system_content = _build_system_prompt()
    if agent_instructions.strip():
        system_content = (
            f"{system_content}\n\nAgent instructions: {agent_instructions.strip()}"
        )

    request_payload = {
        "model": settings.openai_model,
        "response_format": {"type": "json_object"},
        "messages": [
            {"role": "system", "content": system_content},
            {
                "role": "user",
                "content": _build_user_prompt(
                    query_text=query_text,
                    evidence_package=evidence_package,
                    conversation_messages=conversation_messages,
                ),
            },
        ],
    }

    base_url = str(settings.openai_base_url).rstrip("/")
    free_only = settings.openrouter_free_only
    if free_only:
        if (
            base_url != "https://openrouter.ai/api/v1"
            or not settings.openai_model.endswith(":free")
        ):
            raise OpenAICompatibleGenerationError(
                "OpenRouter free-only mode requires its official endpoint and a :free model."
            )
        request_payload.update(
            {
                "provider": {
                    "max_price": {"prompt": 0, "completion": 0, "request": 0},
                    "allow_fallbacks": False,
                },
                "max_tokens": 4096,
                "temperature": 0,
            }
        )
        if settings.openai_model.startswith("nvidia/nemotron"):
            request_payload["reasoning"] = {"effort": "low", "exclude": True}
        for message in request_payload["messages"]:
            message["content"] = re.sub(
                r"[\w.+-]+@[\w.-]+\.[A-Za-z]{2,}",
                "[contact removed]",
                message["content"],
            )
            message["content"] = re.sub(
                r"(?<!\w)\+\d[\d ()-]{7,}\d(?!\w)",
                "[contact removed]",
                message["content"],
            )
    request = urllib.request.Request(
        url=f"{base_url}/chat/completions",
        data=json.dumps(request_payload).encode("utf-8"),
        headers={
            "Authorization": f"Bearer {settings.openai_api_key}",
            "Content-Type": "application/json",
        },
        method="POST",
    )

    def _perform_request() -> str:
        with urllib.request.urlopen(
            request,
            timeout=settings.openai_timeout_seconds,
        ) as response:
            return response.read().decode("utf-8")

    try:
        raw_body = await run_with_retries(
            lambda: asyncio.to_thread(_perform_request),
            max_retries=settings.provider_max_retries,
            backoff_ms=settings.provider_retry_backoff_ms,
        )
    except urllib.error.HTTPError as exc:
        detail = exc.read().decode("utf-8", errors="ignore")
        raise OpenAICompatibleGenerationError(
            f"OpenAI-compatible generation failed with HTTP {exc.code}: {detail}"
        ) from exc
    except urllib.error.URLError as exc:
        raise OpenAICompatibleGenerationError(
            "OpenAI-compatible generation request failed."
        ) from exc

    try:
        response_payload = json.loads(raw_body)
        if free_only:
            try:
                cost = Decimal(str(response_payload.get("usage", {}).get("cost")))
            except (InvalidOperation, ValueError, TypeError) as exc:
                raise OpenAICompatibleGenerationError(
                    "OpenRouter free-only response omitted a valid cost."
                ) from exc
            if not cost.is_finite() or cost != 0:
                raise OpenAICompatibleGenerationError(
                    "OpenRouter free-only response reported a nonzero cost."
                )
            logger.info(
                "openrouter_free_response",
                model=settings.openai_model,
                cost=str(cost),
                usage=response_payload.get("usage", {}),
            )
        content = _extract_message_content(response_payload)
        parsed = _parse_generation_payload(json.loads(content))
    except (json.JSONDecodeError, TypeError, KeyError) as exc:
        raise OpenAICompatibleGenerationError(
            "OpenAI-compatible generation returned invalid JSON."
        ) from exc

    used_items = [
        item
        for item in evidence_package.items
        if item.chunk_id in set(parsed.cited_evidence_ids)
    ]
    support_coverage = min(
        len(used_items) / max(len(evidence_package.items), 1),
        1.0,
    )
    source_diversity = len({source for item in used_items for source in item.sources})

    usage = response_payload.get("usage", {})
    prompt_tokens = int(usage.get("prompt_tokens", 0))
    completion_tokens = int(usage.get("completion_tokens", 0))

    return GroundedAnswerDraft(
        answer_text=parsed.answer_text,
        is_refusal=parsed.is_refusal,
        cited_evidence_ids=parsed.cited_evidence_ids,
        citation_snippets=parsed.citation_snippets,
        generator_provider=f"openai-compatible:{settings.openai_model}",
        support_coverage=round(support_coverage, 4),
        source_diversity=source_diversity,
        token_usage={
            "prompt_tokens": prompt_tokens,
            "completion_tokens": completion_tokens,
            "total_tokens": int(
                usage.get("total_tokens", prompt_tokens + completion_tokens)
            ),
        },
    )
