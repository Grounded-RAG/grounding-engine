"""Network-free source preview; language-model answering lives in provider adapters."""

from __future__ import annotations
from typing import Mapping, Sequence
from app.pipeline.contracts import EvidencePackage, GroundedAnswerDraft


class GroundedGenerationError(RuntimeError):
    """Generation or its source contract failed."""


def generate_grounded_draft(
    *,
    query_text: str,
    evidence_package: EvidencePackage,
    agent_instructions: str = "",
    conversation_messages: Sequence[Mapping[str, str]] = (),
) -> GroundedAnswerDraft:
    """Preview supplied sources uniformly, without pretending to reason locally."""
    if not evidence_package.items:
        return GroundedAnswerDraft(
            "No source passages are available. Connect indexed documents to answer from evidence.",
            [],
            {},
            "local-grounded-v1",
            is_refusal=True,
        )
    items = evidence_package.items
    return GroundedAnswerDraft(
        answer_text="Source preview — no language model is configured.\n\n"
        + "\n\n".join(f"{i.text} [{i.citation_id}]" for i in items),
        cited_evidence_ids=[i.chunk_id for i in items],
        citation_snippets={i.chunk_id: i.text for i in items},
        generator_provider="local-grounded-v1",
        support_coverage=1.0,
        source_diversity=len({s for i in items for s in i.sources}),
        is_source_preview=True,
    )
