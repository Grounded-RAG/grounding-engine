"""Sparse, dense, and fused retrieval helpers."""

from __future__ import annotations

import asyncio
from collections.abc import Iterable
from dataclasses import dataclass, replace
from typing import Literal
from uuid import UUID

from qdrant_client.http.models import ScoredPoint
from sqlalchemy import or_, select
from sqlalchemy.exc import SQLAlchemyError
from sqlalchemy.ext.asyncio import AsyncSession

from app.config import get_settings
from app.core.reranker import RerankerError, resolve_retrieval_reranker
from app.core.telemetry import get_logger
from app.core.query_analysis import QueryPlan, build_query_plan
from app.core.embeddings import EmbeddingError, embed_texts
from app.core.local_embeddings import encode_keywords
from app.models import DocumentChunkRecord, ExecutionTier
from app.core.qdrant_client import (
    VectorStoreError,
    search_dense_points,
    search_keyword_points,
)
from app.pipeline.contracts import FusedRetrievedChunk, RetrievedChunk


class RetrievalError(RuntimeError):
    """Raised when a retrieval path cannot complete safely."""


logger = get_logger("app.retrieval")


@dataclass(frozen=True)
class RetrievalBundle:
    """All retrieval candidates produced for one query."""

    sparse_hits: list[RetrievedChunk]
    dense_hits: list[RetrievedChunk]
    fused_hits: list[FusedRetrievedChunk]
    debug: dict[str, object] | None = None


def _coerce_uuid(value: UUID | str) -> UUID:
    """Coerce UUID-like payload values into UUID instances."""

    return value if isinstance(value, UUID) else UUID(str(value))


def _hits_from_points(
    points: list[ScoredPoint], *, source: Literal["sparse", "dense"]
) -> list[RetrievedChunk]:
    """Convert ordered Qdrant points into ranked retrieval hits."""

    hits: list[RetrievedChunk] = []
    for index, point in enumerate(points, start=1):
        payload = point.payload or {}
        hits.append(
            RetrievedChunk(
                chunk_id=str(payload["chunk_id"]),
                tenant_id=_coerce_uuid(payload["tenant_id"]),
                namespace_id=_coerce_uuid(payload["namespace_id"]),
                document_id=_coerce_uuid(payload["document_id"]),
                chunk_index=int(payload["chunk_index"]),
                text=str(payload["text"]),
                score=float(point.score),
                rank=index,
                source=source,
                section_title=(
                    str(payload["section_title"])
                    if payload.get("section_title") is not None
                    else None
                ),
                section_slug=(
                    str(payload["section_slug"])
                    if payload.get("section_slug") is not None
                    else None
                ),
                chunk_role=str(payload.get("chunk_role") or "body"),
                starts_with_heading=bool(payload.get("starts_with_heading", False)),
                is_list_block=bool(payload.get("is_list_block", False)),
                page_start=payload.get("page_start"),
                page_end=payload.get("page_end"),
            )
        )
    return hits


async def sparse_retrieve_chunks(
    *,
    tenant_id: UUID,
    namespace_id: UUID,
    query_text: str,
    limit: int | None = None,
) -> list[RetrievedChunk]:
    """Retrieve keyword candidates, ranked by BM25, from Qdrant."""

    candidate_limit = limit or get_settings().retrieval_candidate_limit
    try:
        keywords = (
            await asyncio.to_thread(encode_keywords, [query_text], purpose="query")
        )[0]
        if not keywords.indices:
            return []  # The question has only common words, such as "what is it".
        points = await asyncio.to_thread(
            search_keyword_points,
            query_vector=keywords,
            tenant_id=tenant_id,
            namespace_id=namespace_id,
            limit=candidate_limit,
        )
    except EmbeddingError as exc:
        raise RetrievalError("Keyword retrieval failed to encode the query.") from exc
    except VectorStoreError as exc:
        raise RetrievalError("Keyword retrieval query failed.") from exc
    return _hits_from_points(points, source="sparse")


async def dense_retrieve_chunks(
    *,
    tenant_id: UUID,
    namespace_id: UUID,
    query_text: str,
    limit: int | None = None,
) -> list[RetrievedChunk]:
    """Retrieve semantic candidates from Qdrant."""

    candidate_limit = limit or get_settings().retrieval_candidate_limit
    try:
        query_embedding = (await embed_texts([query_text], purpose="query"))[0]
        points = await asyncio.to_thread(
            search_dense_points,
            query_vector=query_embedding.vector,
            tenant_id=tenant_id,
            namespace_id=namespace_id,
            limit=candidate_limit,
        )
    except (EmbeddingError, IndexError, TimeoutError) as exc:
        raise RetrievalError("Dense retrieval failed to embed the query.") from exc
    except VectorStoreError as exc:
        raise RetrievalError("Dense retrieval query failed.") from exc
    return _hits_from_points(points, source="dense")


def _dedupe_retrieval_hits(hits: list[RetrievedChunk]) -> list[RetrievedChunk]:
    """Keep the best occurrence of each chunk within one retrieval source."""

    if not hits:
        return []

    best_by_chunk: dict[str, RetrievedChunk] = {}
    for hit in hits:
        current = best_by_chunk.get(hit.chunk_id)
        if current is None or (hit.rank, -hit.score, hit.chunk_index, hit.chunk_id) < (
            current.rank,
            -current.score,
            current.chunk_index,
            current.chunk_id,
        ):
            best_by_chunk[hit.chunk_id] = hit

    ordered_hits = sorted(
        best_by_chunk.values(),
        key=lambda hit: (
            hit.rank,
            -hit.score,
            hit.chunk_index,
            hit.chunk_id,
        ),
    )
    return [replace(hit, rank=index) for index, hit in enumerate(ordered_hits, start=1)]


def fuse_retrieval_hits(
    *hits_groups: Iterable[RetrievedChunk],
    limit: int | None = None,
    rrf_k: int | None = None,
) -> list[FusedRetrievedChunk]:
    """Fuse sparse and dense results using reciprocal rank fusion."""

    smoothing_constant = rrf_k or get_settings().rrf_smoothing_constant
    fused_by_chunk: dict[str, dict[str, object]] = {}

    for hits_group in hits_groups:
        for hit in hits_group:
            bucket = fused_by_chunk.setdefault(
                hit.chunk_id,
                {
                    "hit": hit,
                    "score": 0.0,
                    "sources": [],
                },
            )
            bucket["score"] = float(bucket["score"]) + 1.0 / (
                smoothing_constant + hit.rank
            )
            sources = bucket["sources"]
            if isinstance(sources, list) and hit.source not in sources:
                sources.append(hit.source)

    fused_hits = [
        FusedRetrievedChunk(
            chunk_id=chunk_id,
            tenant_id=entry["hit"].tenant_id,
            namespace_id=entry["hit"].namespace_id,
            document_id=entry["hit"].document_id,
            chunk_index=entry["hit"].chunk_index,
            text=entry["hit"].text,
            fused_score=float(entry["score"]),
            sources=tuple(sorted(entry["sources"])),
            section_title=entry["hit"].section_title,
            section_slug=entry["hit"].section_slug,
            chunk_role=entry["hit"].chunk_role,
            starts_with_heading=entry["hit"].starts_with_heading,
            is_list_block=entry["hit"].is_list_block,
            page_start=entry["hit"].page_start,
            page_end=entry["hit"].page_end,
        )
        for chunk_id, entry in fused_by_chunk.items()
    ]
    fused_hits.sort(
        key=lambda hit: (
            -hit.fused_score,
            hit.chunk_index,
            hit.chunk_id,
        )
    )
    if limit is None:
        return fused_hits
    return fused_hits[:limit]


async def _apply_enterprise_reranker(
    fused_hits: list[FusedRetrievedChunk],
    *,
    execution_tier: ExecutionTier,
    query_text: str,
    limit: int,
) -> list[FusedRetrievedChunk]:
    """Apply the Enterprise reranker when the active tier requests it."""

    if not fused_hits:
        return [], {
            "attempted": False,
            "applied": False,
            "backend": None,
            "reason": "no_candidates",
        }
    if execution_tier is not ExecutionTier.ENTERPRISE:
        return fused_hits[:limit], {
            "attempted": False,
            "applied": False,
            "backend": None,
            "reason": "non_enterprise_tier",
        }

    settings = get_settings()
    reranker = resolve_retrieval_reranker(
        execution_tier=execution_tier,
        settings=settings,
    )
    try:
        reranker_result = await reranker.rerank(
            query_text=query_text,
            hits=fused_hits[: settings.enterprise_reranker_candidate_limit],
            limit=limit,
        )
    except RerankerError as exc:
        logger.warning(
            "enterprise_reranker_failed",
            error=str(exc),
        )
        return fused_hits[:limit], {
            "attempted": True,
            "applied": False,
            "backend": getattr(reranker, "backend_name", "unknown"),
            "error": str(exc),
        }

    logger.info(
        "enterprise_reranker_applied",
        backend=reranker_result.backend_name,
        applied=reranker_result.applied,
        top_hits=[
            {
                "chunk_id": hit.chunk_id,
                "score": round(hit.score, 4),
            }
            for hit in reranker_result.hits[:3]
        ],
    )

    hit_by_chunk_id = {hit.chunk_id: hit for hit in fused_hits}
    reranked_hits: list[FusedRetrievedChunk] = []
    seen_chunk_ids: set[str] = set()

    for reranked_hit in reranker_result.hits:
        original_hit = hit_by_chunk_id.get(reranked_hit.chunk_id)
        if original_hit is None or reranked_hit.chunk_id in seen_chunk_ids:
            continue
        reranked_hits.append(
            replace(
                original_hit,
                fused_score=reranked_hit.score,
            )
        )
        seen_chunk_ids.add(reranked_hit.chunk_id)

    for hit in fused_hits:
        if hit.chunk_id in seen_chunk_ids:
            continue
        reranked_hits.append(hit)

    final_hits = reranked_hits[:limit]
    return final_hits, {
        "attempted": True,
        "applied": reranker_result.applied,
        "backend": reranker_result.backend_name,
        "top_chunk_ids": [hit.chunk_id for hit in final_hits[:3]],
        "debug": getattr(reranker_result, "debug", {}),
    }


async def _fetch_supporting_context_hits(
    *,
    session: AsyncSession,
    tenant_id: UUID,
    namespace_id: UUID,
    query_plan: QueryPlan,
    fused_hits: list[FusedRetrievedChunk],
) -> list[FusedRetrievedChunk]:
    """Recover nearby/header chunks from already-relevant documents."""

    if not fused_hits:
        return []

    target_indexes_by_doc: dict[UUID, set[int]] = {}
    doc_priority_scores: dict[UUID, float] = {}
    for hit in fused_hits[:5]:
        doc_priority_scores[hit.document_id] = max(
            doc_priority_scores.get(hit.document_id, 0), hit.fused_score
        )
        target_indexes_by_doc.setdefault(hit.document_id, set()).update(
            index for index in (hit.chunk_index - 1, hit.chunk_index + 1) if index >= 0
        )

    clauses = [
        (
            (DocumentChunkRecord.doc_id == document_id)
            & (DocumentChunkRecord.chunk_index.in_(sorted(indexes)))
        )
        for document_id, indexes in target_indexes_by_doc.items()
        if indexes
    ]
    if not clauses:
        return []

    statement = (
        select(DocumentChunkRecord)
        .where(
            DocumentChunkRecord.tenant_id == tenant_id,
            DocumentChunkRecord.namespace_id == namespace_id,
            or_(*clauses),
        )
        .order_by(
            DocumentChunkRecord.doc_id.asc(), DocumentChunkRecord.chunk_index.asc()
        )
    )

    try:
        result = await session.execute(statement)
    except SQLAlchemyError as exc:
        raise RetrievalError("Supporting context retrieval failed.") from exc

    existing_chunk_ids = {hit.chunk_id for hit in fused_hits}
    supplemental_hits: list[FusedRetrievedChunk] = []
    rows = result.scalars() if hasattr(result, "scalars") else []
    for row in rows:
        row_chunk_id = getattr(row, "chunk_id")
        if row_chunk_id in existing_chunk_ids:
            continue

        row_doc_id = getattr(row, "doc_id")
        row_chunk_index = int(getattr(row, "chunk_index"))
        row_section_slug = getattr(row, "section_slug", None)
        row_section_title = getattr(row, "section_title", None)
        row_chunk_role = getattr(row, "chunk_role", "body")
        row_starts_with_heading = bool(getattr(row, "starts_with_heading", False))
        row_is_list_block = bool(getattr(row, "is_list_block", False))
        doc_score = doc_priority_scores.get(row_doc_id, 0.0)
        proximity_score = 0.72

        supplemental_hits.append(
            FusedRetrievedChunk(
                chunk_id=row_chunk_id,
                tenant_id=getattr(row, "tenant_id"),
                namespace_id=getattr(row, "namespace_id"),
                document_id=row_doc_id,
                chunk_index=row_chunk_index,
                text=getattr(row, "chunk_text"),
                fused_score=max(doc_score * proximity_score, 0.0001),
                sources=("context",),
                section_title=row_section_title,
                section_slug=row_section_slug,
                chunk_role=row_chunk_role,
                starts_with_heading=row_starts_with_heading,
                is_list_block=row_is_list_block,
                page_start=getattr(row, "page_start", None),
                page_end=getattr(row, "page_end", None),
            )
        )

    return supplemental_hits


async def retrieve_hybrid_candidates(
    *,
    session: AsyncSession,
    tenant_id: UUID,
    namespace_id: UUID,
    query_text: str,
    query_plan: QueryPlan | None = None,
    limit: int | None = None,
    execution_tier: ExecutionTier = ExecutionTier.STANDARD,
) -> RetrievalBundle:
    """Run configured retrieval paths, then shape candidates into fused-hit form."""

    settings = get_settings()
    retrieval_mode = getattr(settings, "retrieval_mode", "hybrid")
    final_limit = limit or settings.retrieval_candidate_limit
    overfetch_limit = max(
        final_limit,
        final_limit * settings.retrieval_overfetch_factor,
    )
    plan = query_plan or build_query_plan(query_text)

    sparse_hits: list[RetrievedChunk] = []
    dense_hits: list[RetrievedChunk] = []
    for retrieval_query in plan.retrieval_queries:
        if retrieval_mode == "hybrid":
            sparse_hits.extend(
                await sparse_retrieve_chunks(
                    tenant_id=tenant_id,
                    namespace_id=namespace_id,
                    query_text=retrieval_query,
                    limit=overfetch_limit,
                )
            )
        dense_hits.extend(
            await dense_retrieve_chunks(
                tenant_id=tenant_id,
                namespace_id=namespace_id,
                query_text=retrieval_query,
                limit=overfetch_limit,
            )
        )
    sparse_hits = _dedupe_retrieval_hits(sparse_hits)
    dense_hits = _dedupe_retrieval_hits(dense_hits)
    fused_hits = fuse_retrieval_hits(
        sparse_hits,
        dense_hits,
        rrf_k=settings.rrf_smoothing_constant,
    )
    logger.debug(
        "retrieval_results",
        retrieval_mode=retrieval_mode,
        sparse_count=len(sparse_hits),
        dense_count=len(dense_hits),
        retrieved_count=len(fused_hits),
        retrieved_chunks=[
            {
                "chunk_id": hit.chunk_id,
                "rank": index,
                "score": hit.fused_score,
            }
            for index, hit in enumerate(fused_hits[:5], start=1)
        ],
    )
    supporting_hits = await _fetch_supporting_context_hits(
        session=session,
        tenant_id=tenant_id,
        namespace_id=namespace_id,
        query_plan=plan,
        fused_hits=fused_hits,
    )
    if supporting_hits:
        fused_hits = list(fused_hits) + supporting_hits
    fused_hits = sorted(
        fused_hits,
        key=lambda hit: (
            -hit.fused_score,
            str(hit.document_id),
            hit.chunk_index,
            hit.chunk_id,
        ),
    )[: max(final_limit, settings.enterprise_reranker_candidate_limit)]
    fused_hits, reranker_debug = await _apply_enterprise_reranker(
        fused_hits,
        execution_tier=execution_tier,
        query_text=plan.resolved_query_text,
        limit=final_limit,
    )
    return RetrievalBundle(
        sparse_hits=sparse_hits,
        dense_hits=dense_hits,
        fused_hits=fused_hits,
        debug={
            "execution_tier": execution_tier.value,
            "retrieval_queries": list(plan.retrieval_queries),
            "reranker": reranker_debug,
            "top_fused_hits": [
                {
                    "chunk_id": hit.chunk_id,
                    "score": round(hit.fused_score, 4),
                }
                for hit in fused_hits[:3]
            ],
        },
    )
