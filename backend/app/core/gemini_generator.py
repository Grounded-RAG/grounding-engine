"""Gemini transport for the same provider-independent grounded contract."""

from __future__ import annotations
import asyncio
import json
import re
import urllib.error
import urllib.parse
import urllib.request
from typing import Mapping, Sequence

from app.config import get_settings
from app.core.grounded_prompt import (
    GroundedPayload,
    GroundedPayloadError,
    build_system_prompt,
    build_user_prompt,
    parse_payload,
)
from app.core.provider_retry import run_with_retries
from app.pipeline.contracts import EvidencePackage, GroundedAnswerDraft


class GeminiGenerationError(RuntimeError):
    """Gemini transport or output contract failed."""


GeminiResult = GroundedPayload


def _parse_result(payload: dict[str, object]) -> GroundedPayload:
    try:
        return parse_payload(payload)
    except GroundedPayloadError as exc:
        raise GeminiGenerationError(str(exc)) from exc


def _build_prompt(
    *,
    query_text: str,
    evidence_package: EvidencePackage,
    conversation_messages: Sequence[Mapping[str, str]] = (),
) -> str:
    return build_user_prompt(
        query_text=query_text,
        evidence_package=evidence_package,
        conversation_messages=conversation_messages,
    )


def _extract_text_from_candidate(payload: dict[str, object]) -> str:
    """Extract plain text content from the first Gemini candidate."""

    candidates = payload.get("candidates")
    if not isinstance(candidates, list) or not candidates:
        raise GeminiGenerationError("Gemini returned no candidates.")
    first = candidates[0]
    if not isinstance(first, dict):
        raise GeminiGenerationError("Gemini returned a malformed candidate.")
    content = first.get("content")
    if not isinstance(content, dict):
        raise GeminiGenerationError("Gemini returned no candidate content.")
    parts = content.get("parts")
    if not isinstance(parts, list) or not parts:
        raise GeminiGenerationError("Gemini returned no content parts.")

    texts: list[str] = []
    for part in parts:
        if isinstance(part, dict) and isinstance(part.get("text"), str):
            texts.append(part["text"].strip())
    rendered = "\n".join(text for text in texts if text)
    if not rendered:
        raise GeminiGenerationError("Gemini returned empty text content.")
    return rendered


def _coerce_json_text(rendered: str) -> str:
    """Normalize Gemini text output into a best-effort JSON string."""

    stripped = rendered.strip()
    if stripped.startswith("```"):
        stripped = re.sub(r"^```(?:json)?\s*", "", stripped, flags=re.IGNORECASE)
        stripped = re.sub(r"\s*```$", "", stripped)
        stripped = stripped.strip()
    balanced = _extract_balanced_json_object(stripped)
    return balanced or stripped


async def generate_gemini_draft(
    *,
    query_text: str,
    evidence_package: EvidencePackage,
    agent_instructions: str = "",
    conversation_messages: Sequence[Mapping[str, str]] = (),
) -> GroundedAnswerDraft:
    settings = get_settings()
    if getattr(settings, "openrouter_free_only", False):
        raise GeminiGenerationError(
            "Free-only routing requires the OpenRouter adapter."
        )
    if not settings.gemini_api_key:
        raise GeminiGenerationError("GEMINI_API_KEY is not configured.")
    model = (
        settings.gemini_model
        if settings.gemini_model.startswith("models/")
        else f"models/{settings.gemini_model}"
    )
    url = f"{str(settings.gemini_base_url).rstrip('/')}/{urllib.parse.quote(model, safe='/')}:generateContent"
    instructions = build_system_prompt()
    if agent_instructions.strip():
        instructions += "\n\nAgent instructions: " + agent_instructions.strip()
    payload = {
        "systemInstruction": {"parts": [{"text": instructions}]},
        "contents": [
            {
                "role": "user",
                "parts": [
                    {
                        "text": _build_prompt(
                            query_text=query_text,
                            evidence_package=evidence_package,
                            conversation_messages=conversation_messages,
                        )
                    }
                ],
            }
        ],
        "generationConfig": {
            "temperature": 0,
            "maxOutputTokens": 4096,
            "responseMimeType": "application/json",
        },
    }
    request = urllib.request.Request(
        url,
        data=json.dumps(payload).encode(),
        headers={
            "Content-Type": "application/json",
            "x-goog-api-key": settings.gemini_api_key,
        },
        method="POST",
    )

    def perform() -> str:
        with urllib.request.urlopen(
            request, timeout=settings.openai_timeout_seconds
        ) as response:
            return response.read().decode()

    try:
        body = await run_with_retries(
            lambda: asyncio.to_thread(perform),
            max_retries=settings.provider_max_retries,
            backoff_ms=settings.provider_retry_backoff_ms,
        )
        response = json.loads(body)
        parsed = _parse_result(
            json.loads(_coerce_json_text(_extract_text_from_candidate(response)))
        )
    except urllib.error.HTTPError as exc:
        raise GeminiGenerationError(
            f"Gemini generation failed with HTTP {exc.code}."
        ) from exc
    except (urllib.error.URLError, TimeoutError) as exc:
        raise GeminiGenerationError("Gemini generation request failed.") from exc
    except (ValueError, KeyError, TypeError) as exc:
        raise GeminiGenerationError("Gemini generation returned invalid JSON.") from exc
    usage = response.get("usageMetadata", {})
    return GroundedAnswerDraft(
        answer_text=parsed.answer_text,
        cited_evidence_ids=parsed.cited_evidence_ids,
        citation_snippets=parsed.citation_snippets,
        is_refusal=parsed.is_refusal,
        generator_provider=f"gemini:{settings.gemini_model}",
        support_coverage=len(parsed.cited_evidence_ids)
        / max(len(evidence_package.items), 1),
        source_diversity=len(
            {
                s
                for i in evidence_package.items
                if i.chunk_id in parsed.cited_evidence_ids
                for s in i.sources
            }
        ),
        token_usage={
            "prompt_tokens": int(usage.get("promptTokenCount", 0)),
            "completion_tokens": int(usage.get("candidatesTokenCount", 0)),
            "total_tokens": int(usage.get("totalTokenCount", 0)),
        },
    )


def _extract_balanced_json_object(text: str) -> str | None:
    """Try to recover the first balanced JSON object from model output."""

    start = text.find("{")
    if start < 0:
        return None
    depth = 0
    in_string = False
    escaped = False
    for index in range(start, len(text)):
        character = text[index]
        if in_string:
            if escaped:
                escaped = False
            elif character == "\\":
                escaped = True
            elif character == '"':
                in_string = False
            continue
        if character == '"':
            in_string = True
        elif character == "{":
            depth += 1
        elif character == "}":
            depth -= 1
            if depth == 0:
                return text[start : index + 1]
    return None
