"""One provider path for arbitrary questions; no runtime semantic oracles."""

from dataclasses import replace
from unittest.mock import AsyncMock
from uuid import uuid4

import pytest

from app.pipeline.contracts import EvidenceItem, EvidencePackage, GroundedAnswerDraft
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


@pytest.mark.asyncio
@pytest.mark.parametrize(
    "question",
    [
        "When did Nora complete the workshop?",
        "What company does Nora work for?",
        "What is the document about?",
        "What roles has Nora worked in?",
        "Hi",
        "Explain the evidence in your own words.",
        "ይህ ሰነድ ስለ ምን ነው?",
    ],
)
async def test_every_question_reaches_the_same_provider(monkeypatch, question):
    package = evidence()
    draft = GroundedAnswerDraft(
        "Nora works at Cedar. [E001]",
        ["one"],
        {"one": "Nora works at Cedar."},
        "saved-provider",
    )
    provider = AsyncMock(implementation="openai_compatible", provider_name="fixture")
    provider.generate.return_value = draft
    monkeypatch.setattr(
        "app.services.generation.resolve_generation_backend", lambda: provider
    )
    result = await generate_answer_from_evidence(
        query_text=question, evidence_package=package
    )
    assert result.answer_text == draft.answer_text
    provider.generate.assert_awaited_once()
    assert provider.generate.call_args.kwargs["query_text"] == question


@pytest.mark.asyncio
async def test_ordered_conversation_is_sent_without_becoming_source_evidence(
    monkeypatch,
):
    package = evidence()
    provider = AsyncMock(implementation="openai_compatible", provider_name="fixture")
    provider.generate.return_value = GroundedAnswerDraft(
        "Nora works at Cedar. [E001]",
        ["one"],
        {"one": "Nora works at Cedar."},
        "fixture",
    )
    monkeypatch.setattr(
        "app.services.generation.resolve_generation_backend", lambda: provider
    )
    history = (
        {"role": "user", "content": "Tell me about Nora."},
        {"role": "assistant", "content": "Unsupported earlier claim about a salary."},
    )
    await generate_answer_from_evidence(
        query_text="Tell me more.",
        evidence_package=package,
        conversation_messages=history,
    )
    assert provider.generate.call_args.kwargs["conversation_messages"] == history
    assert package.items[0].text == evidence().items[0].text


def test_source_selection_does_not_depend_on_question_type():
    from app.pipeline.contracts import FusedRetrievedChunk
    from app.services.evidence import package_evidence
    from app.services.retrieval import RetrievalBundle

    item = evidence().items[0]
    hit = FusedRetrievedChunk(
        item.chunk_id,
        item.tenant_id,
        item.namespace_id,
        item.document_id,
        0,
        item.text,
        0.9,
        ("dense",),
    )
    bundle = RetrievalBundle(
        [],
        [],
        [
            hit,
            replace(
                hit,
                chunk_id="two",
                chunk_index=1,
                text="Earlier work history.",
                fused_score=0.8,
            ),
        ],
    )
    results = [
        package_evidence(bundle, query_text=q, limit=2).selected_evidence_ids
        for q in [
            "When did it happen?",
            "What roles are listed?",
            "Summarize this.",
            "Hi",
        ]
    ]
    assert results == [["one", "two"]] * 4


def test_refusal_explanation_survives_without_a_magic_sentence():
    from app.services.response_shaping import shape_grounded_response

    package = evidence()
    draft = GroundedAnswerDraft(
        "The supplied passages describe work history but do not establish salary. I can explain the available roles.",
        [],
        {},
        "fixture",
        is_refusal=True,
    )
    result = shape_grounded_response(draft=draft, evidence_package=package)
    assert result.answer == draft.answer_text
    assert result.support_summary == "insufficient"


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


def test_runtime_does_not_dispatch_by_question_type():
    import ast
    from pathlib import Path

    root = Path(__file__).parents[2] / "app"
    assert not (root / "core/resume.py").exists()
    assert not (root / "core/temporal.py").exists()
    for path in root.rglob("*.py"):
        tree = ast.parse(path.read_text())
        for node in ast.walk(tree):
            if isinstance(node, ast.If):
                selectors = [
                    n.attr for n in ast.walk(node.test) if isinstance(n, ast.Attribute)
                ]
                assert not {"query_kind", "answer_mode"} & set(selectors), str(path)
            if isinstance(node, ast.ImportFrom) and node.module:
                assert not node.module.endswith((".resume", ".temporal")), str(path)


@pytest.mark.asyncio
async def test_gemini_uses_the_shared_contract_and_ordered_context_without_network(
    monkeypatch,
):
    import io
    import json
    from types import SimpleNamespace
    from app.core.gemini_generator import generate_gemini_draft

    payload = {
        "answer_text": "The sources do not establish that information.",
        "cited_evidence_ids": [],
        "citation_snippets": {},
        "is_refusal": True,
    }
    requests = []

    def opener(request, **kwargs):
        requests.append(json.loads(request.data))
        return io.BytesIO(
            json.dumps(
                {
                    "candidates": [
                        {"content": {"parts": [{"text": json.dumps(payload)}]}}
                    ],
                    "usageMetadata": {},
                }
            ).encode()
        )

    monkeypatch.setattr("urllib.request.urlopen", opener)
    monkeypatch.setattr(
        "app.core.gemini_generator.get_settings",
        lambda: SimpleNamespace(
            gemini_api_key="synthetic",
            gemini_model="fixture",
            gemini_base_url="https://fixture.example/v1beta",
            openai_timeout_seconds=1,
            provider_max_retries=1,
            provider_retry_backoff_ms=0,
        ),
    )
    history = (
        {"role": "user", "content": "Earlier question."},
        {"role": "assistant", "content": "Earlier unverified answer."},
    )
    result = await generate_gemini_draft(
        query_text="What about that?",
        evidence_package=evidence(),
        conversation_messages=history,
    )
    assert result.is_refusal and result.answer_text == payload["answer_text"]
    body = json.loads(requests[0]["contents"][0]["parts"][0]["text"])
    assert body["question"] == "What about that?"
    assert body["conversation_context"] == list(history)
    assert "query_kind" not in body


def test_privacy_redaction_gaps_restore_only_literal_ordered_source_spans():
    from app.core.citations import normalize_citation_draft

    package = evidence()
    item = replace(
        package.items[0],
        text="Nora manages the delivery team. nora@example.test The team builds search tools.",
    )
    package = replace(package, items=[item])
    draft = GroundedAnswerDraft(
        "Nora manages the delivery team. [E001]",
        ["one"],
        {
            "one": "Nora manages the delivery team. [contact removed] The team builds search tools."
        },
        "fixture",
    )
    restored = normalize_citation_draft(draft=draft, evidence_package=package)
    assert restored.citation_snippets["one"] == item.text
    with pytest.raises(ValueError):
        normalize_citation_draft(
            draft=replace(
                draft,
                citation_snippets={
                    "one": "Nora manages a hospital. [contact removed] The team builds search tools."
                },
            ),
            evidence_package=package,
        )


@pytest.mark.asyncio
async def test_free_only_policy_blocks_an_accidental_gemini_route(monkeypatch):
    from types import SimpleNamespace
    from app.core.gemini_generator import generate_gemini_draft, GeminiGenerationError

    monkeypatch.setattr(
        "app.core.gemini_generator.get_settings",
        lambda: SimpleNamespace(openrouter_free_only=True),
    )
    with pytest.raises(GeminiGenerationError, match="Free-only"):
        await generate_gemini_draft(query_text="Anything", evidence_package=evidence())
