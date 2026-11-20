"""Recorded provider failures replayed through generic provenance validation."""
from uuid import UUID,uuid4
from dataclasses import replace
import pytest
from app.pipeline.contracts import EvidenceItem,EvidencePackage,GroundedAnswerDraft
from app.services.generation import _provider_validation_error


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
