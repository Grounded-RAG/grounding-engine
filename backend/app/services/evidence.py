"""Bounded, question-independent packaging of ranked source evidence."""

from __future__ import annotations
from app.config import get_settings
from app.models import ExecutionTier
from app.pipeline.contracts import EvidenceItem, EvidencePackage
from app.services.retrieval import RetrievalBundle


def package_evidence(
    retrieval_bundle: RetrievalBundle,
    *,
    query_text: str | None = None,
    limit: int | None = None,
    execution_tier: ExecutionTier = ExecutionTier.STANDARD,
) -> EvidencePackage:
    budget = get_settings().evidence_package_limit if limit is None else max(0, limit)
    # Retrieval owns ranking. Packaging never reinterprets the question.
    hits = []
    seen = set()
    scope = None
    for hit in retrieval_bundle.fused_hits:
        if scope is None:
            scope = (hit.tenant_id, hit.namespace_id)
        if (hit.tenant_id, hit.namespace_id) != scope or hit.chunk_id in seen:
            continue
        seen.add(hit.chunk_id)
        if len(hits) < budget:
            hits.append(hit)
    items = [
        EvidenceItem(
            citation_id=f"E{index:03d}",
            chunk_id=h.chunk_id,
            tenant_id=h.tenant_id,
            namespace_id=h.namespace_id,
            document_id=h.document_id,
            chunk_index=h.chunk_index,
            text=h.text,
            score=h.fused_score,
            sources=h.sources,
            section_title=h.section_title,
            section_slug=h.section_slug,
            chunk_role=h.chunk_role,
            starts_with_heading=h.starts_with_heading,
            is_list_block=h.is_list_block,
            page_start=h.page_start,
            page_end=h.page_end,
        )
        for index, h in enumerate(hits, 1)
    ]
    retrieved = list(
        dict.fromkeys(
            [
                h.chunk_id
                for h in [
                    *retrieval_bundle.sparse_hits,
                    *retrieval_bundle.dense_hits,
                    *retrieval_bundle.fused_hits,
                ]
            ]
        )
    )
    return EvidencePackage(retrieved, [i.chunk_id for i in items], items)
