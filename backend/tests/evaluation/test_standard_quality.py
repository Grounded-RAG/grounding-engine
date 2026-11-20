"""Semantic case fixtures exercise the generic response contract, not local QA templates.

These are mocked expected-response regressions, not live model quality scores.
"""

import json
from pathlib import Path
from uuid import uuid4
from unittest.mock import AsyncMock
import pytest
from app.pipeline.contracts import EvidenceItem, EvidencePackage, GroundedAnswerDraft
from app.services.generation import generate_answer_from_evidence
from app.services.response_shaping import shape_grounded_response

CASES = json.loads(
    (Path(__file__).with_name("fixtures") / "standard_quality_cases.json").read_text()
)


@pytest.mark.asyncio
@pytest.mark.parametrize("case", CASES, ids=lambda c: c["name"])
async def test_expected_response_contract_has_no_question_specific_branch(
    monkeypatch, case
):
    scope = uuid4()
    items = [
        EvidenceItem(
            x["citation_id"],
            x["chunk_id"],
            scope,
            scope,
            uuid4(),
            i,
            x["text"],
            x["score"],
            ("dense",),
        )
        for i, x in enumerate(case["evidence"])
    ]
    package = EvidencePackage(
        [i.chunk_id for i in items], [i.chunk_id for i in items], items
    )
    refusal = case["expected_type"] == "generation_error"
    cited = (
        []
        if refusal
        else [
            i
            for label in case["expected_citation_ids"]
            for i in items
            if i.citation_id == label
        ]
    )
    answer = (
        "The provided passages do not establish the requested information."
        if refusal
        else " ".join(case["expected_answer_contains"])
        + " "
        + " ".join("[" + i.citation_id + "]" for i in cited)
    )
    draft = GroundedAnswerDraft(
        answer,
        [i.chunk_id for i in cited],
        {i.chunk_id: i.text for i in cited},
        "expected-response-fixture",
        is_refusal=refusal,
    )
    provider = AsyncMock(implementation="openai_compatible", provider_name="fixture")
    provider.generate.return_value = draft
    monkeypatch.setattr(
        "app.services.generation.resolve_generation_backend", lambda: provider
    )
    result = await generate_answer_from_evidence(
        query_text=case["query"], evidence_package=package
    )
    response = shape_grounded_response(draft=result, evidence_package=package)
    provider.generate.assert_awaited_once()
    assert response.answer == answer
    assert [c.citation_id for c in response.citations] == [i.citation_id for i in cited]
    assert response.support_summary == ("insufficient" if refusal else "grounded")
