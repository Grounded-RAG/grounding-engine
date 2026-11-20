"""Shared pipeline contract regressions."""
from dataclasses import replace
from unittest.mock import AsyncMock
from uuid import uuid4
import pytest
from app.pipeline.contracts import EvidenceItem,EvidencePackage,GroundedAnswerDraft
from app.services.generation import generate_answer_from_evidence


def evidence():
    scope = uuid4()
    item = EvidenceItem(
        "E001",
        "one",
        scope,
        scope,
        uuid4(),
        0,
        "Session date: 2024-03-01\nNora completed the workshop yesterday. Nora works at Cedar.",
        0.9,
        ("dense",),
    )
    return EvidencePackage(["one"], ["one"], [item])


def test_shared_prompt_has_no_question_or_document_type_instructions():
    from app.core.grounded_prompt import build_system_prompt, build_user_prompt

    prompt = build_system_prompt().casefold()
    for bespoke in [
        "résumé",
        "resume",
        "education",
        "graduation",
        "if the question",
        "exact_lookup",
        "boolean_like",
        "query_kind",
        "focus_hints",
    ]:
        assert bespoke not in prompt
    user = build_user_prompt(query_text="Explain this.", evidence_package=evidence())
    assert "Session date: 2024-03-01" in user
    assert "query_kind=" not in user
    assert "focus_hints" not in user
