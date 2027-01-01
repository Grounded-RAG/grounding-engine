"""Presentation restrictions must not overrule supported answers or invent certainty."""

from dataclasses import replace
from uuid import uuid4

import pytest

from app.pipeline.contracts import EvidenceItem, EvidencePackage, GroundedAnswerDraft
from app.services.generation import _provider_validation_error
from app.services.response_shaping import shape_grounded_response
from app.core.grounded_prompt import GroundedPayloadError, parse_payload
from app.core.llm_client import generate_grounded_draft
from app.services.trust import support_summary_for_response


def package(*texts):
    tenant, namespace, document = uuid4(), uuid4(), uuid4()
    items = [
        EvidenceItem(
            f"E{i:03d}",
            f"chunk-{i}",
            tenant,
            namespace,
            document,
            i - 1,
            text,
            1 / 61,
            ("dense",),
        )
        for i, text in enumerate(texts, 1)
    ]
    return EvidencePackage(
        [i.chunk_id for i in items], [i.chunk_id for i in items], items
    )


def draft(text, evidence):
    return GroundedAnswerDraft(
        answer_text=text,
        cited_evidence_ids=["chunk-1"],
        citation_snippets={"chunk-1": evidence.items[0].text},
        generator_provider="offline-fixture",
        support_coverage=1.0,
        source_diversity=1,
    )


def test_one_complete_source_is_not_downgraded_by_rank_or_citation_count():
    evidence = package("The handover owner is Nora Vale.")
    answer = draft("The handover owner is Nora Vale. [E001]", evidence)
    response = shape_grounded_response(draft=answer, evidence_package=evidence)
    assert (
        0.5 < response.confidence_score < 0.6
    )  # Reproduce the old, uncalibrated diagnostic.
    assert response.verification_status == "passed"
    assert response.support_summary == "grounded"
    assert response.degraded_reasons == []
    # Additional unused retrieved passages do not make a supported fact ambiguous.
    evidence = replace(
        evidence,
        items=[
            *evidence.items,
            replace(
                evidence.items[0],
                chunk_id="irrelevant",
                citation_id="E002",
                text="Unrelated parking instructions.",
            ),
        ],
    )
    response = shape_grounded_response(
        draft=replace(answer, support_coverage=0.5), evidence_package=evidence
    )
    assert response.support_summary == "grounded"
    assert response.degraded_reasons == []


def test_a_low_rank_is_not_proof_that_a_literal_answer_is_unsupported():
    evidence = package("The handover owner is Nora Vale.")
    evidence = replace(evidence, items=[replace(evidence.items[0], score=0.001)])
    response = shape_grounded_response(
        draft=replace(draft("Nora Vale [E001]", evidence), support_coverage=0.2),
        evidence_package=evidence,
    )
    assert response.verification_status == "passed"
    assert response.support_summary == "grounded"


def test_summary_can_explain_one_source_despite_other_retrieved_material():
    text = "Nora manages the delivery schedule. She reviews the inspection records. She coordinates the receiving team. The receiving team checks the serial number and packaging before accepting delivery. Purchasing retains the goods received note and inspection photographs. The installation supervisor completes the internal sign-off before handover. The service desk retains the approved rollback instructions. The quality manager archives the final acceptance checklist. The revised launch date takes precedence over the original charter target. This process keeps the delivery and acceptance records available to the operations team."
    evidence = package(text, "Unrelated parking instructions.")
    answer = draft(text + " [E001]", evidence)
    assert len(text.split()) > 80
    assert (
        _provider_validation_error(
            query_text="Summarize the document.",
            evidence_package=evidence,
            draft=answer,
        )
        is None
    )


def test_supported_event_explanation_is_not_rejected_for_two_sentences():
    text = "The team completed the acceptance review. The operations manager accepted the alarm routing and operator training notes."
    evidence = package(text)
    assert (
        _provider_validation_error(
            query_text="What happened during the acceptance review?",
            evidence_package=evidence,
            draft=draft(text + " [E001]", evidence),
        )
        is None
    )


def test_local_source_preview_does_not_simulate_a_resume_answer():
    text = "Nora Vale: Finance Manager\nWORK EXPERIENCE\nFinance Manager: Cedar Advisory Ltd\n03/2023 - Present\nResponsible for preparing quarterly accounts and reviewing budget variances. General Accountant: River Data Centre PLC\n05/2022 - Present\nPrepared monthly reconciliations and processed payroll.\nEDUCATION\nBachelor of Accounting\nSKILLS\nFinancial reporting"
    evidence = package(text)
    answer = generate_grounded_draft(
        query_text="What is the document about?", evidence_package=evidence
    )
    assert "Cedar Advisory" in answer.answer_text
    assert "River Data Centre" in answer.answer_text
    assert "quarterly accounts" in answer.answer_text
    assert "monthly reconciliations" in answer.answer_text
    assert "Present" in answer.answer_text
    assert "Source preview" in answer.answer_text
    assert text in answer.answer_text
    for quote in answer.citation_snippets.values():
        assert " ".join(quote.split()) in " ".join(text.split())


def test_expansion_does_not_turn_a_negated_duty_into_a_responsibility():
    evidence = package(
        "Nora Vale: Finance Manager\nWORK EXPERIENCE\nFinance Manager: Cedar Advisory Ltd\n03/2023 - Present\nNot responsible for processing payroll.\nEDUCATION\nAccounting"
    )
    answer = generate_grounded_draft(
        query_text="What is the document about?", evidence_package=evidence
    )
    assert (
        "Listed responsibilities: responsible for processing payroll"
        not in answer.answer_text.lower()
    )
    assert "Cedar Advisory" in answer.answer_text


def test_conversational_lookup_can_paraphrase_without_an_allowed_word_list():
    evidence = package("Nora Vale is responsible for approving procurement requests.")
    answer = draft("Nora Vale handles purchasing approvals. [E001]", evidence)
    assert (
        _provider_validation_error(
            query_text="Who approves procurement requests?",
            evidence_package=evidence,
            draft=answer,
        )
        is None
    )


def test_boolean_answer_can_explain_without_starting_with_yes_or_no():
    evidence = package("Nora Vale manages payroll processing.")
    answer = draft(
        "The résumé confirms that Nora Vale handles payroll. [E001]", evidence
    )
    assert (
        _provider_validation_error(
            query_text="Does Nora handle payroll?",
            evidence_package=evidence,
            draft=answer,
        )
        is None
    )


def test_uppercase_factual_values_are_not_rejected_as_headings():
    evidence = package("The accounting tool is SAP.")
    answer = replace(
        draft("SAP [E001]", evidence), citation_snippets={"chunk-1": "SAP"}
    )
    assert (
        _provider_validation_error(
            query_text="Which accounting tool is used?",
            evidence_package=evidence,
            draft=answer,
        )
        is None
    )


def test_citation_can_span_adjacent_overlapping_source_chunks():
    from app.core.citations import normalize_citation_draft

    evidence = package(
        "Cedar builds a grounded search platform. It combines sparse and dense retrieval.",
        "It combines sparse and dense retrieval. Nora maintains the application backend.",
    )
    answer = replace(
        draft("Cedar builds a search platform maintained by Nora. [E002]", evidence),
        cited_evidence_ids=["chunk-2"],
        citation_snippets={
            "E002": "Cedar builds a grounded search platform. It combines sparse and dense retrieval. Nora maintains the application backend."
        },
    )
    result = normalize_citation_draft(draft=answer, evidence_package=evidence)
    assert set(result.cited_evidence_ids) == {"chunk-1", "chunk-2"}
    for key, quote in result.citation_snippets.items():
        assert quote in next(i.text for i in evidence.items if i.chunk_id == key)
    assert "[E001]" in result.answer_text


def test_cross_chunk_quote_does_not_bridge_missing_or_foreign_sources():
    import pytest
    from app.core.citations import CitationNormalizationError, normalize_citation_draft

    evidence = package(
        "Cedar builds a grounded search platform. It combines sparse and dense retrieval.",
        "It combines sparse and dense retrieval. Nora maintains the application backend.",
    )
    answer = replace(
        draft("Nora maintains Cedar. [E002]", evidence),
        cited_evidence_ids=["chunk-2"],
        citation_snippets={
            "chunk-2": "Cedar builds a grounded search platform. It combines sparse and dense retrieval. Nora maintains the application backend."
        },
    )
    for second in [
        replace(evidence.items[1], chunk_index=4),
        replace(evidence.items[1], tenant_id=uuid4()),
        replace(evidence.items[1], document_id=uuid4()),
    ]:
        with pytest.raises(CitationNormalizationError):
            normalize_citation_draft(
                draft=answer,
                evidence_package=replace(evidence, items=[evidence.items[0], second]),
            )


def test_cross_chunk_quote_can_repeat_the_input_overlap_without_inventing_a_quote():
    from app.core.citations import normalize_citation_draft

    evidence = package(
        "Cedar builds a grounded search platform. It combines sparse and dense retrieval.",
        "It combines sparse and dense retrieval. Nora maintains the application backend.",
    )
    answer = replace(
        draft("Nora maintains the search platform. [E002]", evidence),
        cited_evidence_ids=["chunk-2"],
        citation_snippets={"E002": " ".join(i.text for i in evidence.items)},
    )
    result = normalize_citation_draft(draft=answer, evidence_package=evidence)
    assert len(result.cited_evidence_ids) == 2
    assert result.citation_snippets == {i.chunk_id: i.text for i in evidence.items}


def test_source_preview_is_never_labelled_a_grounded_answer():
    evidence = package("Employees receive twenty-five days of paid vacation.")
    preview = generate_grounded_draft(
        query_text="What is the salary of the chief executive?",
        evidence_package=evidence,
    )
    response = shape_grounded_response(draft=preview, evidence_package=evidence)
    assert response.verification_status == "degraded"
    assert response.support_summary == "insufficient"
    assert response.degraded_reasons == ["SOURCE_PREVIEW_ONLY"]
    assert len(response.citations) == 1
    # The stored run recomputes its label from the saved reasons.
    assert (
        support_summary_for_response(
            confidence_score=response.confidence_score,
            degraded_reasons=response.degraded_reasons,
            citation_count=len(response.citations),
        )
        == "insufficient"
    )


@pytest.mark.parametrize(
    ("ids", "snippets"),
    [([None], {"E001": ""}), (["E001"], {"E001": "Paid vacation."}), (None, None)],
)
def test_refusal_with_untidy_citations_is_still_a_refusal(ids, snippets):
    parsed = parse_payload(
        {
            "answer_text": "The sources do not give the salary.",
            "cited_evidence_ids": ids,
            "citation_snippets": snippets,
            "is_refusal": True,
        }
    )
    assert parsed.is_refusal
    assert parsed.answer_text == "The sources do not give the salary."
    assert parsed.cited_evidence_ids == []
    assert parsed.citation_snippets == {}


def test_answer_with_untidy_citations_is_still_rejected():
    with pytest.raises(GroundedPayloadError):
        parse_payload(
            {
                "answer_text": "The salary is 100.",
                "cited_evidence_ids": [None],
                "citation_snippets": {"E001": ""},
                "is_refusal": False,
            }
        )


def test_citation_shows_the_page_range_of_its_passage():
    evidence = package("The handover owner is Nora Vale.")
    evidence = replace(
        evidence, items=[replace(evidence.items[0], page_start=12, page_end=13)]
    )
    response = shape_grounded_response(
        draft=draft("Nora Vale [E001]", evidence), evidence_package=evidence
    )
    assert response.citations[0].page_start == 12
    assert response.citations[0].page_end == 13
