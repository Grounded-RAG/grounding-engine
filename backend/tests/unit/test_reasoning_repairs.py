"""Offline regressions from stored free-model failures and an anonymized résumé."""

from uuid import UUID, uuid4
from dataclasses import replace

import pytest

from app.core.llm_client import generate_grounded_draft
from app.core.temporal import generate_relative_date_draft
from app.pipeline.contracts import EvidenceItem, EvidencePackage, GroundedAnswerDraft
from app.services.generation import _provider_validation_error


RESUME = """Nora Vale: Finance Manager
WORK EXPERIENCE
Finance Manager: Cedar Advisory
Ltd
03/2023 - Present
,
Metro City
Prepared accounts and financial reports. General Accountant: River Data Centre PLC
05/2022 - Present
,
Metro City
Prepared monthly reconciliations.
EDUCATION
Bachelor of Accounting
"""


def package(*texts):
    tenant, namespace = uuid4(), uuid4()
    items = [
        EvidenceItem(
            f"E{i:03d}",
            f"chunk-{i}",
            tenant,
            namespace,
            uuid4(),
            i - 1,
            text,
            0.9,
            ("dense",),
        )
        for i, text in enumerate(texts, 1)
    ]
    return EvidencePackage(
        [i.chunk_id for i in items], [i.chunk_id for i in items], items
    )


def test_source_date_label_survives_heading_and_metadata_on_same_line():
    text = "HARBOR REVIEW MINUTES Session date: 2024-03-01 Distribution: delivery team\n\nThe Harbor acceptance review concluded yesterday."
    draft = generate_relative_date_draft(
        query_text="On what date did the Harbor acceptance review conclude?",
        evidence_package=package(text),
    )
    assert "29 February 2024" in draft.answer_text
    assert "Session date: 2024-03-01" in draft.citation_snippets["chunk-1"]


def test_stated_date_can_include_a_short_grounded_explanation():
    evidence = package(
        "Session date: 2025-01-01\nThe Lumen field deployment finished two days ago."
    )
    draft = GroundedAnswerDraft(
        answer_text="30 December 2024. The session is dated 1 January 2025 and says the deployment finished two days earlier. [E001]",
        cited_evidence_ids=["chunk-1"],
        citation_snippets={"chunk-1": evidence.items[0].text},
        generator_provider="replay",
    )
    assert (
        _provider_validation_error(
            query_text="On what date did the Lumen field deployment finish?",
            evidence_package=evidence,
            draft=draft,
        )
        is None
    )


def test_known_citation_labels_and_ordered_excerpts_become_a_real_source_span():
    from app.core.citations import normalize_citation_draft

    source = "Session date: 2025-01-01 Prepared for operations. The Lumen deployment finished two days ago."
    evidence = package(source)
    draft = GroundedAnswerDraft(
        answer_text="30 December 2024 [E001]",
        cited_evidence_ids=["E001"],
        citation_snippets={
            "E001": "Session date: 2025-01-01 ... The Lumen deployment finished two days ago."
        },
        generator_provider="replay",
    )
    fixed = normalize_citation_draft(draft=draft, evidence_package=evidence)
    assert fixed.cited_evidence_ids == ["chunk-1"]
    assert fixed.citation_snippets["chunk-1"] == source


def test_omitted_intervening_receipt_text_is_restored_without_inventing_a_quote():
    from app.core.citations import normalize_citation_draft

    source = "The cabinet arrived on 6 May 2024. No transport damage was recorded. Handover is due exactly 14 calendar days later."
    evidence = package(source)
    draft = GroundedAnswerDraft(
        answer_text="20 May 2024",
        cited_evidence_ids=["chunk-1"],
        citation_snippets={
            "chunk-1": "The cabinet arrived on 6 May 2024. Handover is due exactly 14 calendar days later."
        },
        generator_provider="replay",
    )
    assert (
        normalize_citation_draft(
            draft=draft, evidence_package=evidence
        ).citation_snippets["chunk-1"]
        == source
    )


@pytest.mark.parametrize(
    "snippet",
    [
        "The cabinet arrived on 7 May 2024.",
        "Handover is due exactly 14 calendar days later. The cabinet arrived on 6 May 2024.",
    ],
)
def test_citation_repair_rejects_invented_or_reversed_excerpts(snippet):
    from app.core.citations import CitationNormalizationError, normalize_citation_draft

    evidence = package(
        "The cabinet arrived on 6 May 2024. No damage. Handover is due exactly 14 calendar days later."
    )
    draft = GroundedAnswerDraft(
        answer_text="20 May 2024",
        cited_evidence_ids=["chunk-1"],
        citation_snippets={"chunk-1": snippet},
        generator_provider="replay",
    )
    with pytest.raises(CitationNormalizationError):
        normalize_citation_draft(draft=draft, evidence_package=evidence)


def test_unknown_citation_label_is_never_guessed():
    from app.core.citations import CitationNormalizationError, normalize_citation_draft

    evidence = package("The cabinet arrived on 6 May 2024.")
    draft = GroundedAnswerDraft(
        answer_text="6 May 2024",
        cited_evidence_ids=["E999"],
        citation_snippets={"E999": evidence.items[0].text},
        generator_provider="replay",
    )
    with pytest.raises(CitationNormalizationError):
        normalize_citation_draft(draft=draft, evidence_package=evidence)


def test_resume_employer_answer_reports_both_present_roles_and_the_limit():
    draft = generate_grounded_draft(
        query_text="What company does Nora work for?", evidence_package=package(RESUME)
    )
    assert "Cedar Advisory Ltd" in draft.answer_text
    assert "River Data Centre PLC" in draft.answer_text
    assert "Present" in draft.answer_text
    assert "both" in draft.answer_text.lower() or "two" in draft.answer_text.lower()
    assert any(
        word in draft.answer_text.lower() for word in ("confirm", "single", "which")
    )
    assert draft.cited_evidence_ids


def test_resume_summary_names_the_document_type_instead_of_a_city():
    draft = generate_grounded_draft(
        query_text="What is the document about?", evidence_package=package(RESUME)
    )
    assert any(word in draft.answer_text.lower() for word in ("résumé", "resume"))
    assert "Nora Vale" in draft.answer_text
    assert "Finance Manager" in draft.answer_text
    assert "about Metro City" not in draft.answer_text


def test_resume_extractor_does_not_answer_for_an_unrelated_person():
    from app.core.resume import generate_resume_draft

    assert (
        generate_resume_draft(
            query_text="What company does Theo work for?",
            evidence_package=package(RESUME),
        )
        is None
    )


def test_two_hop_person_bridge_wins_over_repeated_project_mentions():
    from app.pipeline.contracts import FusedRetrievedChunk
    from app.services.evidence import package_evidence
    from app.services.retrieval import RetrievalBundle

    tenant, namespace = uuid4(), uuid4()
    texts = [
        (
            "charter",
            "The Seabrook retrofit project lead is Elena Varga. The charter does not state her employer.",
            0.9,
        ),
        ("delivery", "The Seabrook retrofit cabinet arrived on 6 May 2024.", 0.85),
        ("change", "The Seabrook retrofit launch date changed to 20 May 2024.", 0.8),
        ("register", "Elena Varga is employed by Asterfield Engineering.", 0.4),
        (
            "supplier",
            "Asterfield Engineering escalation email is support@asterfield.example.",
            0.3,
        ),
    ]
    hits = [
        FusedRetrievedChunk(key, tenant, namespace, uuid4(), 0, text, score, ("dense",))
        for key, text, score in texts
    ]
    evidence = package_evidence(
        RetrievalBundle([], [], hits),
        query_text="Which company employs the Seabrook retrofit project lead?",
        limit=2,
    )
    assert set(evidence.selected_evidence_ids) == {"charter", "register"}
    evidence = package_evidence(
        RetrievalBundle([], [], hits),
        query_text="What is the escalation email for the company that employs the Seabrook retrofit project lead?",
        limit=3,
    )
    assert set(evidence.selected_evidence_ids) == {"charter", "register", "supplier"}


def test_date_explanation_cannot_add_an_unsupported_location():
    evidence = package(
        "Session date: 2024-03-01\nMira completed the Aurora workshop yesterday."
    )
    draft = GroundedAnswerDraft(
        answer_text="29 February 2024 in Paris [E001]",
        cited_evidence_ids=["chunk-1"],
        citation_snippets={"chunk-1": evidence.items[0].text},
        generator_provider="replay",
    )
    assert (
        _provider_validation_error(
            query_text="When did Mira complete the Aurora workshop?",
            evidence_package=evidence,
            draft=draft,
        )
        is not None
    )


def test_date_from_updated_metadata_is_not_a_session_anchor():
    from app.core.temporal import TemporalReasoningError

    with pytest.raises(TemporalReasoningError):
        generate_relative_date_draft(
            query_text="When did Mira complete the Aurora workshop?",
            evidence_package=package(
                "Document updated date: 2024-03-01\nMira completed the Aurora workshop yesterday."
            ),
        )


def test_supported_field_can_be_answered_in_a_natural_sentence():
    evidence = package("Nora works for Cedar Advisory Ltd.")
    draft = GroundedAnswerDraft(
        answer_text="According to the résumé, Nora works for Cedar Advisory Ltd. [E001]",
        cited_evidence_ids=["chunk-1"],
        citation_snippets={"chunk-1": evidence.items[0].text},
        generator_provider="replay",
    )
    assert (
        _provider_validation_error(
            query_text="What company does Nora work for?",
            evidence_package=evidence,
            draft=draft,
        )
        is None
    )


def test_calendar_day_offset_has_an_explicit_dated_event_not_an_estimate():
    evidence = package(
        "The Seabrook control cabinet was delivered on 6 May 2024. An earlier carrier estimate of 2 May 2024 was not the actual delivery date. The installation handover is due exactly 14 calendar days after the actual cabinet delivery date. Count the delivery date as day zero."
    )
    draft = generate_relative_date_draft(
        query_text="What is the Seabrook installation handover deadline, calculated from the actual cabinet delivery?",
        evidence_package=evidence,
    )
    assert draft is not None
    assert "20 May 2024" in draft.answer_text


@pytest.mark.parametrize("index", range(6))
def test_recorded_nemotron_answer_passes_citation_and_reasoning_checks_offline(index):
    import json
    import re
    from pathlib import Path
    from app.core.citations import normalize_citation_draft
    from app.services.response_shaping import shape_grounded_response

    saved = json.loads(
        (
            Path(__file__).parents[1]
            / "evaluation/fixtures/reasoning_provider_replays.json"
        ).read_text()
    )
    evidence = package(*(source["text"] for source in saved["sources"].values()))
    # Keep the source IDs used in the original provider prompt and response.
    evidence = EvidencePackage(
        list(saved["sources"]),
        list(saved["sources"]),
        [
            replace(item, chunk_id=cid, document_id=UUID(cid.split(":chunk:")[0]))
            for item, cid in zip(evidence.items, saved["sources"])
        ],
    )
    record = saved["responses"][index]
    payload = record["response"]
    draft = GroundedAnswerDraft(
        answer_text=payload["answer_text"],
        cited_evidence_ids=payload["cited_evidence_ids"],
        citation_snippets=payload["citation_snippets"],
        generator_provider="offline-recorded-response",
    )
    draft = normalize_citation_draft(draft=draft, evidence_package=evidence)
    assert (
        _provider_validation_error(
            query_text=record["question"], evidence_package=evidence, draft=draft
        )
        is None
    )
    response = shape_grounded_response(draft=draft, evidence_package=evidence)
    assert re.search(record["expected_pattern"], response.answer, re.I)
    assert response.citations


def test_negated_calendar_rule_is_not_a_confirmed_deadline():
    from app.core.temporal import TemporalReasoningError

    with pytest.raises(TemporalReasoningError):
        generate_relative_date_draft(
            query_text="What is the cabinet handover deadline?",
            evidence_package=package(
                "The cabinet was delivered on 6 May 2024. The handover is not due exactly 14 calendar days after the cabinet delivery date."
            ),
        )


def test_missing_information_message_scopes_the_gap_to_retrieved_passages():
    from app.services.query import _degraded_reason_for_generation_exception

    _, message = _degraded_reason_for_generation_exception(
        Exception("Structured responses require at least one citation."),
        query_text="What salary is listed?",
    )
    assert "retrieved" in message
    assert "full document" in message


def test_document_alias_is_rejected_when_more_than_one_chunk_could_match():
    from app.core.citations import CitationNormalizationError, normalize_citation_draft

    evidence = package(
        "Nora works for Cedar Advisory.", "Cedar Advisory has a second office."
    )
    same_doc = evidence.items[0].document_id
    evidence = replace(
        evidence,
        items=[evidence.items[0], replace(evidence.items[1], document_id=same_doc)],
    )
    doc_id = str(same_doc)
    draft = GroundedAnswerDraft(
        answer_text="Cedar Advisory",
        cited_evidence_ids=[doc_id],
        citation_snippets={doc_id: evidence.items[0].text},
        generator_provider="replay",
    )
    with pytest.raises(CitationNormalizationError):
        normalize_citation_draft(draft=draft, evidence_package=evidence)


@pytest.mark.parametrize("case_id", ["hop_two_employer", "hop_three_escalation"])
def test_actual_recorded_retrieval_candidates_retain_the_required_bridge_chain(case_id):
    import json
    from pathlib import Path
    from app.pipeline.contracts import FusedRetrievedChunk
    from app.services.evidence import package_evidence
    from app.services.retrieval import RetrievalBundle

    saved = json.loads(
        (
            Path(__file__).parents[1]
            / "evaluation/fixtures/reasoning_provider_replays.json"
        ).read_text()
    )
    record = next(row for row in saved["responses"] if row["case_id"] == case_id)
    tenant, namespace = uuid4(), uuid4()
    hits = [
        FusedRetrievedChunk(
            cid,
            tenant,
            namespace,
            UUID(cid.split(":chunk:")[0]),
            0,
            saved["sources"][cid]["text"],
            1 / (rank + 1),
            ("dense",),
        )
        for rank, cid in enumerate(record["retrieved_chunk_ids"])
    ]
    evidence = package_evidence(
        RetrievalBundle([], [], hits), query_text=record["question"], limit=3
    )
    sources = {saved["sources"][item.chunk_id]["source"] for item in evidence.items}
    assert set(record["required_sources"]) <= sources
    assert len(evidence.items) <= 3


@pytest.mark.asyncio
async def test_chat_date_answer_explains_the_anchored_calculation_without_a_provider(
    monkeypatch,
):
    from app.services.generation import generate_answer_from_evidence

    def forbidden():
        raise AssertionError(
            "A provider must not be used for supported date arithmetic."
        )

    monkeypatch.setattr("app.services.generation.resolve_generation_backend", forbidden)
    evidence = package(
        "Session date: 2024-03-01\nMira completed the Aurora workshop yesterday."
    )
    draft = await generate_answer_from_evidence(
        query_text="When did Mira complete the Aurora workshop?",
        evidence_package=evidence,
        conversational=True,
    )
    assert "29 February 2024" in draft.answer_text
    assert "1 March 2024" in draft.answer_text
    assert "yesterday" in draft.answer_text


def test_missing_query_alignment_also_explains_the_scope():
    from app.services.query import _degraded_reason_for_generation_exception

    _, message = _degraded_reason_for_generation_exception(
        Exception("could not derive query-aligned support"),
        query_text="What is the annual salary?",
    )
    assert "retrieved" in message and "full document" in message


def test_missing_field_explanation_preserves_readable_possessive_question():
    from app.services.query import _missing_information_message

    message = _missing_information_message("What is Nora's annual salary?")
    assert "the annual salary" in message
    assert "nora s" not in message


def test_resume_summary_cites_the_chunk_containing_education_and_skills():
    first = RESUME.split('EDUCATION')[0]
    evidence = package(first, 'EDUCATION\nBachelor of Accounting\nSKILLS\nFinancial reporting')
    evidence = replace(evidence, items=[evidence.items[0], replace(evidence.items[1], document_id=evidence.items[0].document_id)])
    draft = generate_grounded_draft(query_text='What is the document about?', evidence_package=evidence)
    assert 'chunk-2' in draft.cited_evidence_ids
    assert 'EDUCATION' in draft.citation_snippets['chunk-2']
    assert 'SKILLS' in draft.citation_snippets['chunk-2']
