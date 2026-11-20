"""Date regressions are model/evidence cases, never local question handlers."""

from unittest.mock import AsyncMock
from uuid import uuid4
import pytest
from app.pipeline.contracts import EvidenceItem, EvidencePackage, GroundedAnswerDraft
from app.services.generation import generate_answer_from_evidence

CASES = [
    (
        "Session date: 2024-03-01\nMira completed the workshop yesterday.",
        "29 February 2024",
    ),
    (
        "Session date: 2025-01-01\nThe deployment finished two days ago.",
        "30 December 2024",
    ),
    (
        "Delivery occurred on 6 May 2024. Handover is due 14 calendar days after delivery.",
        "20 May 2024",
    ),
]


@pytest.mark.asyncio
@pytest.mark.parametrize("source,answer", CASES)
async def test_date_regression_uses_provider_and_preserves_source_anchor(
    monkeypatch, source, answer
):
    scope = uuid4()
    item = EvidenceItem(
        "E001", "event", scope, scope, uuid4(), 0, source, 0.9, ("dense",)
    )
    package = EvidencePackage(["event"], ["event"], [item])
    backend = AsyncMock(
        implementation="openai_compatible", provider_name="saved-fixture"
    )
    backend.generate.return_value = GroundedAnswerDraft(
        answer + " [E001]", ["event"], {"event": source}, "saved-fixture"
    )
    monkeypatch.setattr(
        "app.services.generation.resolve_generation_backend", lambda: backend
    )
    result = await generate_answer_from_evidence(
        query_text="When did it happen?", evidence_package=package
    )
    backend.generate.assert_awaited_once()
    assert result.answer_text == answer + " [E001]"
    assert result.citation_snippets["event"] == " ".join(source.split())


@pytest.mark.asyncio
async def test_missing_anchor_has_a_model_explanation_not_a_guessed_local_date(
    monkeypatch,
):
    source = "Mira completed the workshop yesterday."
    scope = uuid4()
    item = EvidenceItem(
        "E001", "event", scope, scope, uuid4(), 0, source, 0.9, ("dense",)
    )
    backend = AsyncMock(implementation="openai_compatible", provider_name="fixture")
    backend.generate.return_value = GroundedAnswerDraft(
        "The passage says yesterday, but it supplies no reference date to resolve it.",
        [],
        {},
        "fixture",
        is_refusal=True,
    )
    monkeypatch.setattr(
        "app.services.generation.resolve_generation_backend", lambda: backend
    )
    result = await generate_answer_from_evidence(
        query_text="When did Mira finish?",
        evidence_package=EvidencePackage(["event"], ["event"], [item]),
    )
    assert result.is_refusal
    assert "reference date" in result.answer_text
    backend.generate.assert_awaited_once()
