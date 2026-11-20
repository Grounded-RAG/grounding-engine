"""Provider contracts and failures; no template-generator assertions."""
import uuid
from unittest.mock import AsyncMock
import pytest
from app.core.llm_client import GroundedGenerationError,generate_grounded_draft
from app.core.gemini_generator import GeminiGenerationError,_coerce_json_text
from app.core.openai_generator import OpenAICompatibleGenerationError
from app.pipeline.contracts import EvidenceItem,EvidencePackage,GroundedAnswerDraft
from app.services.generation import GenerationBackend,generate_answer_from_evidence


def test_exact_validation_accepts_three_connected_supporting_chunks():
    from app.services.generation import _provider_validation_error

    texts = [
        "Nora Vale works for Meridian Labs.",
        "Meridian Labs has its headquarters in Elm Harbor.",
        "Elm Harbor is a city in Canada.",
    ]
    items = [_evidence_item(citation_id=f"E{i:03d}", chunk_id=f"chunk-{i}", text=text)
             for i, text in enumerate(texts, 1)]
    package = EvidencePackage([i.chunk_id for i in items], [i.chunk_id for i in items], items)
    draft = GroundedAnswerDraft(
        answer_text="Canada [E001] [E002] [E003]",
        cited_evidence_ids=[i.chunk_id for i in items],
        citation_snippets={i.chunk_id: i.text for i in items}, generator_provider="test",
    )
    assert _provider_validation_error(
        query_text="Which country is home to the company that employs Nora Vale?",
        evidence_package=package, draft=draft,
    ) is None


def test_standard_citation_contract_does_not_claim_semantic_verification():
    from app.services.generation import _provider_validation_error

    items = [
        _evidence_item(citation_id="E001", chunk_id="start", text="The pilot started in January 2023."),
        _evidence_item(citation_id="E002", chunk_id="end", text="The pilot ended in June 2023."),
    ]
    draft = GroundedAnswerDraft(
        answer_text="January 2023 in Paris; June 2023 in Berlin [E001] [E002]",
        cited_evidence_ids=[i.chunk_id for i in items],
        citation_snippets={i.chunk_id: i.text for i in items}, generator_provider="test",
    )
    assert _provider_validation_error(
        query_text="When did the pilot start and end?",
        evidence_package=EvidencePackage(["start", "end"], ["start", "end"], items),
        draft=draft,
    ) is None


def test_local_generation_keeps_the_full_multi_hop_support_chain():
    from dataclasses import replace

    base = _evidence_item(citation_id="E001", chunk_id="person", text="Nora Vale works for Meridian Labs.")
    items = [base,
        replace(base, citation_id="E002", chunk_id="company", document_id=uuid.uuid4(),
                text="Meridian Labs has its headquarters in Elm Harbor."),
        replace(base, citation_id="E003", chunk_id="city", document_id=uuid.uuid4(),
                text="Elm Harbor is a city in Canada."),
    ]
    draft = generate_grounded_draft(
        query_text="Which country is home to the company that employs Nora Vale?",
        evidence_package=EvidencePackage([i.chunk_id for i in items], [i.chunk_id for i in items], items),
    )
    assert "Canada" in draft.answer_text
    assert set(draft.cited_evidence_ids) == {"person", "company", "city"}
    assert all(label in draft.answer_text for label in ["[E001]", "[E002]", "[E003]"])


@pytest.mark.asyncio()
@pytest.mark.parametrize("error", [OpenAICompatibleGenerationError("unavailable"), TimeoutError()])
async def test_generation_does_not_repeat_exhausted_provider_requests(monkeypatch, error) -> None:
    """Transport retries belong to the provider client, not a second outer loop."""

    backend = AsyncMock()
    backend.implementation = "openai_compatible"
    backend.provider_name = "openai_compatible_v1"
    backend.generate.side_effect = error
    monkeypatch.setattr("app.services.generation.resolve_generation_backend", lambda: backend)
    with pytest.raises(GroundedGenerationError, match="configured generation provider"):
        await generate_answer_from_evidence(
            query_text="Explain hybrid retrieval",
            evidence_package=EvidencePackage([], [], []),
        )
    assert backend.generate.await_count == 1


@pytest.mark.asyncio()
async def test_generation_accepts_supported_answer_with_context_prefix(monkeypatch) -> None:
    """A harmless prefix must not reject a cited, supported explanation."""

    text = "Hybrid retrieval merges sparse and dense search results."
    draft = GroundedAnswerDraft(
        answer_text=f"Based on the context, {text} [E001]",
        cited_evidence_ids=["chunk-1"],
        citation_snippets={"chunk-1": text},
        generator_provider="test-provider",
        support_coverage=1.0,
        source_diversity=1,
    )
    backend = AsyncMock()
    backend.implementation = "openai_compatible"
    backend.provider_name = "openai_compatible_v1"
    backend.generate.return_value = draft
    monkeypatch.setattr("app.services.generation.resolve_generation_backend", lambda: backend)
    package = EvidencePackage(["chunk-1"], ["chunk-1"], [
        _evidence_item(citation_id="E001", chunk_id="chunk-1", text=text),
    ])
    assert await generate_answer_from_evidence(
        query_text="Explain hybrid retrieval", evidence_package=package,
    ) == draft
    assert backend.generate.await_count == 1


def _evidence_item(*, citation_id: str, chunk_id: str, text: str) -> EvidenceItem:
    return EvidenceItem(
        citation_id=citation_id,
        chunk_id=chunk_id,
        tenant_id=uuid.uuid4(),
        namespace_id=uuid.uuid4(),
        document_id=uuid.uuid4(),
        chunk_index=0,
        text=text,
        score=0.9,
        sources=("dense", "sparse"),
    )


def test_coerce_json_text_recovers_fenced_json_object() -> None:
    """Gemini JSON coercion should recover fenced JSON cleanly."""

    rendered = """```json
{"is_refusal":false,"answer_mode":"exact_lookup","answer_text":"Heliox Transit","cited_chunk_ids":["chunk-1"],"citation_snippets":[{"chunk_id":"chunk-1","snippet":"Heliox Transit"}]}
```"""

    assert _coerce_json_text(rendered) == (
        '{"is_refusal":false,"answer_mode":"exact_lookup","answer_text":"Heliox Transit","cited_chunk_ids":["chunk-1"],'
        '"citation_snippets":[{"chunk_id":"chunk-1","snippet":"Heliox Transit"}]}'
    )


def test_coerce_json_text_recovers_first_balanced_object_from_preface() -> None:
    """Gemini JSON coercion should recover the first balanced object from noisy text."""

    rendered = (
        'Here is the JSON:\n'
        '{"is_refusal":false,"answer_mode":"exact_lookup","answer_text":"9 electric vans","cited_chunk_ids":["chunk-1"],'
        '"citation_snippets":[{"chunk_id":"chunk-1","snippet":"9 electric vans"}]}\n'
        'Thanks.'
    )

    assert _coerce_json_text(rendered).startswith('{"is_refusal":false,"answer_mode":"exact_lookup","answer_text":"9 electric vans"')


@pytest.mark.asyncio()
async def test_generate_answer_from_evidence_delegates_to_generation_backend(monkeypatch) -> None:
    """The generation service should delegate to the grounded generator backend."""

    evidence_package = EvidencePackage(
        retrieved_chunk_ids=["chunk-1"],
        selected_evidence_ids=["chunk-1"],
        items=[
            _evidence_item(
                citation_id="E001",
                chunk_id="chunk-1",
                text="Grounded returns answers anchored in retrieved evidence.",
            ),
        ],
    )

    monkeypatch.setattr(
        "app.services.generation.resolve_generation_backend",
        lambda: GenerationBackend(
            provider_name="local_grounded_v1",
            implementation="local",
        ),
    )

    draft = await generate_answer_from_evidence(
        query_text="What does grounded return?",
        evidence_package=evidence_package,
    )

    assert "Grounded returns answers anchored in retrieved evidence. [E001]" in draft.answer_text
    assert "Source preview" in draft.answer_text
    assert draft.generator_provider == "local-grounded-v1"
    assert draft.support_coverage == 1.0


@pytest.mark.asyncio()
async def test_generate_answer_from_evidence_reports_openai_backend_failure(monkeypatch) -> None:
    """Provider-backed generation should fail closed instead of using local fallback."""

    evidence_package = EvidencePackage(
        retrieved_chunk_ids=["chunk-1"],
        selected_evidence_ids=["chunk-1"],
        items=[
            _evidence_item(
                citation_id="E001",
                chunk_id="chunk-1",
                text="Grounded returns answers anchored in retrieved evidence.",
            ),
        ],
    )

    monkeypatch.setattr(
        "app.services.generation.resolve_generation_backend",
        lambda: GenerationBackend(
            provider_name="openai_compatible_v1",
            implementation="openai_compatible",
        ),
    )

    async def fake_generate_openai_compatible_draft(**kwargs):
        del kwargs
        raise OpenAICompatibleGenerationError("provider unavailable")

    monkeypatch.setattr(
        "app.services.generation.generate_openai_compatible_draft",
        fake_generate_openai_compatible_draft,
    )

    with pytest.raises(GroundedGenerationError, match="configured generation provider"):
        await generate_answer_from_evidence(
            query_text="What does grounded return?",
            evidence_package=evidence_package,
        )


@pytest.mark.asyncio()
async def test_generate_answer_from_evidence_reports_gemini_backend_failure(monkeypatch) -> None:
    """Gemini-backed generation should fail closed when unavailable."""

    evidence_package = EvidencePackage(
        retrieved_chunk_ids=["chunk-1"],
        selected_evidence_ids=["chunk-1"],
        items=[
            _evidence_item(
                citation_id="E001",
                chunk_id="chunk-1",
                text="Grounded returns answers anchored in retrieved evidence.",
            ),
        ],
    )

    monkeypatch.setattr(
        "app.services.generation.resolve_generation_backend",
        lambda: GenerationBackend(
            provider_name="gemini_v1",
            implementation="gemini",
        ),
    )

    async def fake_generate_gemini_draft(**kwargs):
        del kwargs
        raise GeminiGenerationError("provider unavailable")

    monkeypatch.setattr(
        "app.services.generation.generate_gemini_draft",
        fake_generate_gemini_draft,
    )

    with pytest.raises(GroundedGenerationError, match="configured generation provider"):
        await generate_answer_from_evidence(
            query_text="What does grounded return?",
            evidence_package=evidence_package,
        )


@pytest.mark.asyncio()
async def test_source_backed_provider_wording_is_not_rejected_by_token_subset(monkeypatch) -> None:
    """Standard provenance checks do not establish response quality from word overlap."""

    evidence_package = EvidencePackage(
        retrieved_chunk_ids=["chunk-1"],
        selected_evidence_ids=["chunk-1"],
        items=[
            _evidence_item(
                citation_id="E001",
                chunk_id="chunk-1",
                text="The city purchased 12 electric vans from Voltara Mobility.",
            ),
        ],
    )

    monkeypatch.setattr(
        "app.services.generation.resolve_generation_backend",
        lambda: GenerationBackend(
            provider_name="gemini_v1",
            implementation="gemini",
        ),
    )

    async def fake_generate_gemini_draft(**kwargs):
        del kwargs
        return GroundedAnswerDraft(
            answer_text="I found relevant information about Voltara Mobility.",
            cited_evidence_ids=["chunk-1"],
            citation_snippets={"chunk-1": "The city purchased 12 electric vans from Voltara Mobility."},
            generator_provider="gemini:gemini-2.5-flash",
            support_coverage=1.0,
            source_diversity=1,
        )

    monkeypatch.setattr(
        "app.services.generation.generate_gemini_draft",
        fake_generate_gemini_draft,
    )

    result = await generate_answer_from_evidence(
            query_text="Which company supplied the vans?",
            evidence_package=evidence_package,
        )

    assert result.cited_evidence_ids


@pytest.mark.asyncio()
async def test_extra_heading_citation_does_not_discard_a_supported_name(monkeypatch) -> None:
    """An extra real heading is not a reason to discard the cited name."""

    evidence_package = EvidencePackage(
        retrieved_chunk_ids=["chunk-name", "chunk-experience"],
        selected_evidence_ids=["chunk-name", "chunk-experience"],
        items=[
            _evidence_item(
                citation_id="E001",
                chunk_id="chunk-name",
                text="Samrawit Gebremaryam Bahta\nsamrawit@example.com",
            ),
            _evidence_item(
                citation_id="E002",
                chunk_id="chunk-experience",
                text="PROFESSIONAL EXPERIENCE\nAI Engineer at iCog Labs working on grounded retrieval systems.",
            ),
        ],
    )

    monkeypatch.setattr(
        "app.services.generation.resolve_generation_backend",
        lambda: GenerationBackend(
            provider_name="gemini_v1",
            implementation="gemini",
        ),
    )

    async def fake_generate_gemini_draft(**kwargs):
        del kwargs
        from app.pipeline.contracts import GroundedAnswerDraft

        return GroundedAnswerDraft(
            answer_text="Samrawit Gebremaryam Bahta [E001] PROFESSIONAL EXPERIENCE [E002]",
            cited_evidence_ids=["chunk-name", "chunk-experience"],
            citation_snippets={
                "chunk-name": "Samrawit Gebremaryam Bahta",
                "chunk-experience": "PROFESSIONAL EXPERIENCE",
            },
            generator_provider="gemini:gemini-2.5-flash",
            support_coverage=1.0,
            source_diversity=2,
        )

    monkeypatch.setattr(
        "app.services.generation.generate_gemini_draft",
        fake_generate_gemini_draft,
    )

    result = await generate_answer_from_evidence(
            query_text="What is the name of the person?",
            evidence_package=evidence_package,
        )

    assert result.cited_evidence_ids


@pytest.mark.asyncio()
async def test_generate_answer_from_evidence_rejects_weak_provider_summary_answer(monkeypatch) -> None:
    """Fragmentary provider summaries should fail closed."""

    evidence_package = EvidencePackage(
        retrieved_chunk_ids=["chunk-header", "chunk-sections"],
        selected_evidence_ids=["chunk-header", "chunk-sections"],
        items=[
            _evidence_item(
                citation_id="E001",
                chunk_id="chunk-header",
                text=(
                    "Samrawit Gebremaryam Bahta\n"
                    "EDUCATION\nBSc in Software Engineering"
                ),
            ),
            _evidence_item(
                citation_id="E002",
                chunk_id="chunk-sections",
                text=(
                    "PROFESSIONAL EXPERIENCE\nAI Engineer at iCog Labs\n"
                    "TECHNICAL SKILLS\nPython, Go, TypeScript"
                ),
            ),
        ],
    )

    monkeypatch.setattr(
        "app.services.generation.resolve_generation_backend",
        lambda: GenerationBackend(
            provider_name="gemini_v1",
            implementation="gemini",
        ),
    )

    async def fake_generate_gemini_draft(**kwargs):
        del kwargs
        from app.pipeline.contracts import GroundedAnswerDraft

        return GroundedAnswerDraft(
            answer_text="across heterogeneous datasets. [E001]",
            cited_evidence_ids=["chunk-header"],
            citation_snippets={
                "chunk-header": "across heterogeneous datasets.",
            },
            generator_provider="gemini:gemini-2.5-flash",
            support_coverage=0.5,
            source_diversity=1,
        )

    monkeypatch.setattr(
        "app.services.generation.generate_gemini_draft",
        fake_generate_gemini_draft,
    )

    with pytest.raises(GroundedGenerationError, match="configured generation provider"):
        await generate_answer_from_evidence(
            query_text="What is this dataset about?",
            evidence_package=evidence_package,
        )


@pytest.mark.asyncio()
async def test_generate_answer_from_evidence_allows_two_chunk_provider_answer_for_start_end_lookup(
    monkeypatch,
) -> None:
    """Exact multi-part lookups should allow two cited chunks when both are needed."""

    evidence_package = EvidencePackage(
        retrieved_chunk_ids=["chunk-start", "chunk-end"],
        selected_evidence_ids=["chunk-start", "chunk-end"],
        items=[
            _evidence_item(
                citation_id="E001",
                chunk_id="chunk-start",
                text="Pilot Overview\nIn January 2025, the city of Lydon launched the electric van pilot.",
            ),
            _evidence_item(
                citation_id="E002",
                chunk_id="chunk-end",
                text="Pilot Overview\nThe pilot lasted for six months and ended in June 2025.",
            ),
        ],
    )

    monkeypatch.setattr(
        "app.services.generation.resolve_generation_backend",
        lambda: GenerationBackend(
            provider_name="gemini_v1",
            implementation="gemini",
        ),
    )

    async def fake_generate_gemini_draft(**kwargs):
        del kwargs
        return GroundedAnswerDraft(
            answer_text="It started in January 2025 and ended in June 2025.",
            cited_evidence_ids=["chunk-start", "chunk-end"],
            citation_snippets={
                "chunk-start": "In January 2025, the city of Lydon launched the electric van pilot.",
                "chunk-end": "The pilot lasted for six months and ended in June 2025.",
            },
            generator_provider="gemini:gemini-2.5-flash",
            support_coverage=1.0,
            source_diversity=1,
        )

    monkeypatch.setattr(
        "app.services.generation.generate_gemini_draft",
        fake_generate_gemini_draft,
    )

    draft = await generate_answer_from_evidence(
        query_text="When did the pilot start and end?",
        evidence_package=evidence_package,
    )

    assert draft.answer_text == "It started in January 2025 and ended in June 2025."
    assert draft.generator_provider == "gemini:gemini-2.5-flash"


@pytest.mark.asyncio()
async def test_generate_answer_from_evidence_rejects_heading_only_provider_collection_answer(monkeypatch) -> None:
    """Provider list answers should fail closed when they echo headings."""

    evidence_package = EvidencePackage(
        retrieved_chunk_ids=["chunk-paper-tools"],
        selected_evidence_ids=["chunk-paper-tools"],
        items=[
            _evidence_item(
                citation_id="E001",
                chunk_id="chunk-paper-tools",
                text=(
                    "The What-If Tool demonstrates how visual analytics can support model debugging, "
                    "feature sensitivity analysis, and fairness inspection with low coding overhead. "
                    "Together with SHAP and LIME, it shows how XAI tooling is entering practical engineering workflows."
                ),
            ),
        ],
    )

    monkeypatch.setattr(
        "app.services.generation.resolve_generation_backend",
        lambda: GenerationBackend(
            provider_name="gemini_v1",
            implementation="gemini",
        ),
    )

    async def fake_generate_gemini_draft(**kwargs):
        del kwargs
        from app.pipeline.contracts import GroundedAnswerDraft

        return GroundedAnswerDraft(
            answer_text="2. Methods, Technologies, and Tools [E001]",
            cited_evidence_ids=["chunk-paper-tools"],
            citation_snippets={
                "chunk-paper-tools": "2. Methods, Technologies, and Tools",
            },
            generator_provider="gemini:gemini-2.5-flash",
            support_coverage=1.0,
            source_diversity=1,
        )

    monkeypatch.setattr(
        "app.services.generation.generate_gemini_draft",
        fake_generate_gemini_draft,
    )

    with pytest.raises(GroundedGenerationError, match="configured generation provider"):
        await generate_answer_from_evidence(
            query_text="What are the tools?",
            evidence_package=evidence_package,
        )
