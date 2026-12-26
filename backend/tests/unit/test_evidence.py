"""Generic ranking, scope and evidence budgets; no question-type selectors."""

from dataclasses import replace
from uuid import uuid4
import pytest
from app.models import ExecutionTier
from app.pipeline.contracts import FusedRetrievedChunk
from app.services.evidence import package_evidence
from app.services.retrieval import RetrievalBundle


def bundle():
    scope = uuid4()
    doc = uuid4()
    return RetrievalBundle(
        [],
        [],
        [
            FusedRetrievedChunk(
                str(i), scope, scope, doc, i, text, 1 / (i + 1), ("dense",)
            )
            for i, text in enumerate(
                [
                    "Nora Vale: AI Engineering Lead at Cedar.",
                    "Earlier work: Junior Back-End Developer at River. Built APIs.",
                    "Session date: 2024-03-01. Nora finished the review yesterday.",
                    "Education: two study programs with dates. Completion status is not given.",
                ]
            )
        ],
    )


@pytest.mark.parametrize(
    "question",
    [
        "What are her roles?",
        "When did the review finish?",
        "Summarize the document.",
        "What is her name?",
        "Hi",
        "Is that complete?",
        "Which company employs Nora?",
    ],
)
def test_packaging_is_identical_for_every_question(question):
    result = package_evidence(bundle(), query_text=question, limit=4)
    assert result.selected_evidence_ids == ["0", "1", "2", "3"]
    assert [i.citation_id for i in result.items] == ["E001", "E002", "E003", "E004"]


@pytest.mark.parametrize("limit", [0, 1, 2, 4])
@pytest.mark.parametrize("tier", list(ExecutionTier))
def test_budget_is_honored_for_every_explicit_execution_tier(limit, tier):
    result = package_evidence(bundle(), limit=limit, execution_tier=tier)
    assert len(result.items) == limit


def test_scope_and_duplicate_guards_apply_without_question_inference():
    source = bundle()
    primary = source.fused_hits[0]
    source = replace(
        source,
        fused_hits=[
            primary,
            primary,
            replace(primary, chunk_id="foreign-tenant", tenant_id=uuid4()),
            replace(primary, chunk_id="foreign-namespace", namespace_id=uuid4()),
        ],
    )
    result = package_evidence(source, limit=8)
    assert result.selected_evidence_ids == ["0"]
    assert result.items[0].text == primary.text


def test_multi_hop_sources_are_retained_as_ranked_evidence_not_answered_locally():
    source = bundle()
    base = source.fused_hits[0]
    texts = [
        "Nora works for Cedar Labs.",
        "Cedar Labs is based in Elm Harbor.",
        "Elm Harbor is in Canada.",
    ]
    source = replace(
        source,
        fused_hits=[
            replace(base, chunk_id=str(i), document_id=uuid4(), text=text)
            for i, text in enumerate(texts)
        ],
    )
    result = package_evidence(
        source, query_text="Which country is home to her employer?", limit=3
    )
    assert result.selected_evidence_ids == ["0", "1", "2"]
    assert [i.text for i in result.items] == texts
