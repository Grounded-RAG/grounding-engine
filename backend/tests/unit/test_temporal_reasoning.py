"""Offline regressions for source-anchored event dates; no benchmark or provider calls."""

from dataclasses import replace
from uuid import uuid4

import pytest

from app.core.llm_client import GroundedGenerationError, generate_grounded_draft
from app.pipeline.contracts import ChunkingConfig, FusedRetrievedChunk
from app.pipeline.orchestrator import build_chunk_manifest
from app.pipeline.contracts import EvidenceItem, EvidencePackage, GroundedAnswerDraft
from app.services.generation import (
    _provider_validation_error,
    generate_answer_from_evidence,
)
from app.services.response_shaping import shape_grounded_response
from app.services.verification import verify_critical_response
from app.services.evidence import package_evidence
from app.services.retrieval import RetrievalBundle


def _package(text: str) -> EvidencePackage:
    item = EvidenceItem(
        citation_id="E001",
        chunk_id="event",
        tenant_id=uuid4(),
        namespace_id=uuid4(),
        document_id=uuid4(),
        chunk_index=0,
        text=text,
        score=0.9,
        sources=("dense", "sparse"),
    )
    return EvidencePackage(["event"], ["event"], [item])


QUESTION = "When did Mira complete the Aurora workshop?"


@pytest.mark.parametrize(
    ("anchor", "relative", "expected"),
    [
        ("2024-03-01", "yesterday", "29 February 2024"),
        ("1 January 2024", "yesterday", "31 December 2023"),
        ("1:56 pm on 8 May, 2023", "yesterday", "7 May 2023"),
        ("2024-03-01", "today", "1 March 2024"),
        ("2024-12-31", "tomorrow", "1 January 2025"),
        ("2024-03-01", "3 days ago", "27 February 2024"),
        ("2024-03-01", "last Monday", "26 February 2024"),
        ("2024-03-04", "last Monday", "26 February 2024"),
    ],
)
def test_local_generation_resolves_event_date_from_source_anchor(
    anchor, relative, expected
):
    package = _package(
        f"Session date: {anchor}\nMira completed the Aurora workshop {relative}."
    )
    draft = generate_grounded_draft(query_text=QUESTION, evidence_package=package)
    assert draft.answer_text == f"{expected} [E001]"
    assert draft.cited_evidence_ids == ["event"]
    quote = draft.citation_snippets["event"]
    assert anchor in quote and relative in quote
    assert quote in package.items[0].text


@pytest.mark.parametrize(
    "text",
    [
        "Mira completed the Aurora workshop yesterday.",
        "Session date: 2024-02-30\nMira completed the Aurora workshop yesterday.",
        "Document updated: 2024-03-01\nMira completed the Aurora workshop yesterday.",
        "Mira completed the Aurora workshop yesterday.\nSession date: 2024-03-01",
        "Session date: 2024-03-01\nMira did not complete the Aurora workshop yesterday.",
        "Session date: 2024-03-01\nMira may complete the Aurora workshop tomorrow.",
        "Session date: 2024-03-01\nMira will complete the Aurora workshop tomorrow.",
        "Session date: 2024-03-01\nIf Mira completes the Aurora workshop tomorrow, she will celebrate.",
        "Session date: 2024-03-01\nMira completed the Aurora workshop last month.",
        "Session date: 2024-03-01\nMira completed the Aurora workshop yesterday.\n"
        "Session date: 2024-04-01\nMira completed the Aurora workshop yesterday.",
    ],
)
def test_local_generation_does_not_guess_missing_imprecise_or_conflicting_dates(text):
    with pytest.raises(GroundedGenerationError, match="date|anchor"):
        generate_grounded_draft(query_text=QUESTION, evidence_package=_package(text))


def test_relative_date_uses_its_own_session_not_the_latest_session():
    package = _package(
        "Session date: 2024-03-01\nMira completed the Aurora workshop yesterday.\n"
        "Session date: 2024-04-01\nTheo went swimming yesterday."
    )
    draft = generate_grounded_draft(query_text=QUESTION, evidence_package=package)
    assert draft.answer_text == "29 February 2024 [E001]"
    assert "2024-04-01" not in draft.citation_snippets["event"]


def test_lowercase_date_question_does_not_use_another_persons_event():
    with pytest.raises(GroundedGenerationError, match="date|event"):
        generate_grounded_draft(
            query_text=QUESTION.casefold(),
            evidence_package=_package(
                "Session date: 2024-03-01\nTheo completed the Aurora workshop yesterday."
            ),
        )


def test_vague_when_question_does_not_select_an_arbitrary_event_date():
    with pytest.raises(GroundedGenerationError, match="meaningful query"):
        generate_grounded_draft(
            query_text="When?",
            evidence_package=_package(
                "Session date: 2024-03-01\nMira completed the Aurora workshop yesterday."
            ),
        )


def test_date_reasoning_survives_real_chunking_and_evidence_selection():
    scope = uuid4()
    manifest = build_chunk_manifest(
        document_id=scope,
        text="Session date: 2024-03-01\nMira completed the Aurora workshop yesterday.",
        source_artifact_key="synthetic-session.txt",
        config=ChunkingConfig(max_tokens=64, overlap_tokens=0),
    )
    hits = [
        FusedRetrievedChunk(
            chunk_id=chunk.chunk_id,
            tenant_id=scope,
            namespace_id=scope,
            document_id=scope,
            chunk_index=chunk.chunk_index,
            text=chunk.text,
            fused_score=0.9,
            sources=("dense",),
        )
        for chunk in manifest.chunks
    ]
    package = package_evidence(RetrievalBundle([], [], hits), query_text=QUESTION)
    draft = generate_grounded_draft(query_text=QUESTION, evidence_package=package)
    response = shape_grounded_response(draft=draft, evidence_package=package)
    assert response.answer == "29 February 2024 [E001]"
    assert response.citations[0].chunk_id in package.selected_evidence_ids


@pytest.mark.parametrize(
    ("answer", "accepted"),
    [
        ("29 February 2024", True),
        ("1 March 2024", False),
        ("28 February 2024", False),
        ("29 February 2024 in Paris", False),
    ],
)
def test_provider_validation_accepts_only_the_supported_date_derivation(
    answer, accepted
):
    package = _package(
        "Session date: 2024-03-01\nMira completed the Aurora workshop yesterday."
    )
    draft = GroundedAnswerDraft(
        answer_text=f"{answer} [E001]",
        cited_evidence_ids=["event"],
        citation_snippets={"event": "Mira completed the Aurora workshop yesterday."},
        generator_provider="test-provider",
    )
    error = _provider_validation_error(
        query_text=QUESTION, evidence_package=package, draft=draft
    )
    assert (error is None) is accepted


def test_relative_date_does_not_borrow_an_anchor_from_another_document():
    package = _package("Mira completed the Aurora workshop yesterday.")
    anchor = replace(
        package.items[0],
        chunk_id="unrelated",
        document_id=uuid4(),
        text="Session date: 2024-03-01",
    )
    package = EvidencePackage(
        ["event", "unrelated"], ["event", "unrelated"], [*package.items, anchor]
    )
    with pytest.raises(GroundedGenerationError, match="date|anchor"):
        generate_grounded_draft(query_text=QUESTION, evidence_package=package)


@pytest.mark.asyncio()
async def test_known_relative_date_is_resolved_without_calling_a_model(monkeypatch):
    def forbidden_backend():
        pytest.fail("Deterministic date reasoning must not call a model backend")

    monkeypatch.setattr(
        "app.services.generation.resolve_generation_backend", forbidden_backend
    )
    draft = await generate_answer_from_evidence(
        query_text=QUESTION,
        evidence_package=_package(
            "DATE: 2024-03-01\nMira completed the Aurora workshop yesterday."
        ),
    )
    assert draft.answer_text == "29 February 2024 [E001]"


@pytest.mark.parametrize(
    ("answer", "decision"),
    [
        ("29 February 2024 [E001]", "accept"),
        ("1 March 2024 [E001]", "refuse"),
    ],
)
def test_critical_verification_checks_the_date_derivation_not_literal_word_overlap(
    answer, decision
):
    package = _package(
        "Session date: 2024-03-01\nMira completed the Aurora workshop yesterday."
    )
    draft = GroundedAnswerDraft(
        answer_text=answer,
        cited_evidence_ids=["event"],
        citation_snippets={"event": package.items[0].text},
        generator_provider="local-grounded-v1",
        support_coverage=1.0,
        source_diversity=2,
    )
    result = verify_critical_response(
        response=shape_grounded_response(draft=draft, evidence_package=package),
        evidence_package=package,
        query_text=QUESTION,
    )
    assert result.decision == decision
