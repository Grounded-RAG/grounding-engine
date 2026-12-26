"""Grounded generation helpers built on top of packaged evidence."""

from __future__ import annotations

from dataclasses import dataclass
from typing import Mapping, Sequence
import re

from app.config import get_settings
from app.core.citations import CitationNormalizationError, normalize_citation_draft
from app.core.gemini_generator import GeminiGenerationError, generate_gemini_draft
from app.core.llm_client import GroundedGenerationError, generate_grounded_draft
from app.core.openai_generator import (
    OpenAICompatibleGenerationError,
    generate_openai_compatible_draft,
)
from app.core.telemetry import get_logger
from app.pipeline.contracts import EvidenceItem, EvidencePackage, GroundedAnswerDraft


logger = get_logger("app.generation")


@dataclass(frozen=True)
class GenerationBackend:
    """One concrete grounded generation backend."""

    provider_name: str
    implementation: str = "local"

    async def generate(
        self,
        *,
        query_text: str,
        evidence_package: EvidencePackage,
        agent_instructions: str = "",
        conversation_messages: Sequence[Mapping[str, str]] = (),
    ) -> GroundedAnswerDraft:
        if self.implementation == "gemini":
            return await generate_gemini_draft(
                query_text=query_text,
                evidence_package=evidence_package,
                agent_instructions=agent_instructions,
                conversation_messages=conversation_messages,
            )
        if self.implementation == "openai_compatible":
            return await generate_openai_compatible_draft(
                query_text=query_text,
                evidence_package=evidence_package,
                agent_instructions=agent_instructions,
                conversation_messages=conversation_messages,
            )
        return generate_grounded_draft(
            query_text=query_text,
            evidence_package=evidence_package,
            agent_instructions=agent_instructions,
            conversation_messages=conversation_messages,
        )


_GENERATION_BACKENDS = {
    "local_grounded_v1": GenerationBackend(
        provider_name="local_grounded_v1",
        implementation="local",
    ),
    "gemini_v1": GenerationBackend(
        provider_name="gemini_v1",
        implementation="gemini",
    ),
    "openai_compatible_v1": GenerationBackend(
        provider_name="openai_compatible_v1",
        implementation="openai_compatible",
    ),
}


def resolve_generation_backend() -> GenerationBackend:
    """Return the configured grounded generation backend."""

    backend_name = get_settings().generator_backend
    try:
        return _GENERATION_BACKENDS[backend_name]
    except KeyError as exc:
        raise RuntimeError(
            f"Unsupported generator backend configured: {backend_name}."
        ) from exc


def _normalize_text(text: str) -> str:
    return re.sub(r"\s+", " ", text).strip().casefold()


def _strip_answer_citations(text: str) -> str:
    return re.sub(r"\[[^\]]+\]", "", text).strip()


def _snippet_matches_evidence(*, snippet: str, evidence_text: str) -> bool:
    normalized_snippet = _normalize_text(snippet)
    normalized_evidence = _normalize_text(evidence_text)
    if not normalized_snippet or not normalized_evidence:
        return False
    return normalized_snippet in normalized_evidence


def _resolve_cited_items(
    *,
    evidence_package: EvidencePackage,
    draft: GroundedAnswerDraft,
) -> tuple[list[EvidenceItem], str | None]:
    """Resolve cited chunk IDs into evidence items with strict chunk-ID semantics."""

    if len(set(draft.cited_evidence_ids)) != len(draft.cited_evidence_ids):
        return [], "provider returned duplicate cited chunk IDs"

    item_by_chunk_id = {item.chunk_id: item for item in evidence_package.items}
    cited_items: list[EvidenceItem] = []
    for chunk_id in draft.cited_evidence_ids:
        item = item_by_chunk_id.get(chunk_id)
        if item is None:
            return [], "provider returned unknown cited chunk IDs"
        cited_items.append(item)
    return cited_items, None


def _validate_citation_contract(
    *,
    evidence_package: EvidencePackage,
    draft: GroundedAnswerDraft,
) -> tuple[list[EvidenceItem], list[str], str | None]:
    """Validate cited chunk IDs and snippet grounding."""

    cited_items, error = _resolve_cited_items(
        evidence_package=evidence_package,
        draft=draft,
    )
    if error is not None:
        return [], [], error

    snippets: list[str] = []
    for item in cited_items:
        snippet = draft.citation_snippets.get(item.chunk_id)
        if not snippet or not snippet.strip():
            return [], [], "provider omitted citation snippets for cited chunks"
        if not _snippet_matches_evidence(snippet=snippet, evidence_text=item.text):
            return (
                [],
                [],
                "provider citation snippet was not grounded in cited evidence",
            )
        snippets.append(snippet.strip())

    if set(draft.citation_snippets) != {item.chunk_id for item in cited_items}:
        return (
            [],
            [],
            "provider citation snippets did not align exactly with cited chunk IDs",
        )
    return cited_items, snippets, None


def _provider_validation_error(
    *,
    query_text: str,
    evidence_package: EvidencePackage,
    draft: GroundedAnswerDraft,
) -> str | None:
    """Return a provider validation error string, or None when the draft is acceptable."""

    if len(draft.answer_text) > 24000:
        return "provider answer exceeded the response size limit"
    normalized_answer = _normalize_text(_strip_answer_citations(draft.answer_text))
    if not normalized_answer:
        return "provider returned an empty answer"
    if draft.is_refusal:
        return (
            "provider refusal cited evidence"
            if draft.cited_evidence_ids or draft.citation_snippets
            else None
        )

    if not draft.cited_evidence_ids:
        return "provider non-refusal omitted cited chunk IDs"

    cited_items, snippets, citation_error = _validate_citation_contract(
        evidence_package=evidence_package,
        draft=draft,
    )
    if citation_error is not None:
        return citation_error

    return None


async def generate_answer_from_evidence(
    *,
    query_text: str,
    evidence_package: EvidencePackage,
    agent_instructions: str = "",
    conversational: bool = False,
    conversation_messages: Sequence[Mapping[str, str]] = (),
) -> GroundedAnswerDraft:
    """Generate a grounded answer draft using the current generation backend."""

    backend = resolve_generation_backend()
    _last_exc: Exception | None = None

    for _attempt in range(2):
        try:
            draft = await backend.generate(
                query_text=query_text,
                evidence_package=evidence_package,
                agent_instructions=agent_instructions,
                conversation_messages=conversation_messages,
            )
            try:
                draft = normalize_citation_draft(
                    draft=draft, evidence_package=evidence_package
                )
            except CitationNormalizationError as exc:
                raise GroundedGenerationError(str(exc)) from exc
            validation_error = _provider_validation_error(
                query_text=query_text,
                evidence_package=evidence_package,
                draft=draft,
            )
            if validation_error is not None:
                _last_exc = GroundedGenerationError(validation_error)
                logger.warning(
                    "generation_validation_failed_will_retry",
                    attempt=_attempt,
                    reason=validation_error,
                )
                continue
            return draft
        except GroundedGenerationError as exc:
            if backend.implementation == "local":
                raise
            _last_exc = exc
            logger.warning(
                "generation_provider_failed",
                attempt=_attempt,
                configured_backend=backend.provider_name,
                reason=str(exc),
            )
            break
        except (
            GeminiGenerationError,
            OpenAICompatibleGenerationError,
            TimeoutError,
        ) as exc:
            _last_exc = exc
            logger.warning(
                "generation_provider_failed",
                attempt=_attempt,
                configured_backend=backend.provider_name,
                reason=str(exc),
            )
            # Provider clients already exhausted their bounded transport retries.
            break

    raise GroundedGenerationError(
        "The configured generation provider could not produce a grounded answer."
    ) from _last_exc
