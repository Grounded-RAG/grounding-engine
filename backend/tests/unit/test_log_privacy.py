"""User questions and document text must never reach application logs."""

from __future__ import annotations

from types import SimpleNamespace
from uuid import uuid4

import pytest

from app.core.query_analysis import build_query_plan
from app.pipeline.contracts import EvidenceItem, EvidencePackage, RetrievedChunk
from app.services import external_fallback, query, retrieval

QUESTION = "What is Nora Zanzibar's salary?"
DOCUMENT_TEXT = "Nora Zanzibar earns 91000 per year."
SECRETS = ("zanzibar", "salary", "91000")


class _RecordingLogger:
    def __init__(self) -> None:
        self.events: list[tuple[str, dict[str, object]]] = []

    def _record(self, event: str, **fields: object) -> None:
        self.events.append((event, fields))

    debug = info = warning = error = _record


def _assert_logged_without_content(logger: _RecordingLogger, event: str) -> None:
    assert event in [name for name, _ in logger.events]
    logged = repr(logger.events).casefold()
    assert [secret for secret in SECRETS if secret in logged] == []


def test_query_identification_log_omits_the_question(monkeypatch) -> None:
    logger = _RecordingLogger()
    monkeypatch.setattr(query, "logger", logger)

    query._log_query_identification(query_plan=build_query_plan(QUESTION))

    _assert_logged_without_content(logger, "query_identified")


def test_selected_evidence_log_omits_document_text(monkeypatch) -> None:
    logger = _RecordingLogger()
    monkeypatch.setattr(query, "logger", logger)
    item = EvidenceItem(
        citation_id="E001",
        chunk_id="chunk-1",
        tenant_id=uuid4(),
        namespace_id=uuid4(),
        document_id=uuid4(),
        chunk_index=0,
        text=DOCUMENT_TEXT,
        score=0.1,
        sources=("dense",),
        section_title="Zanzibar salary",
        section_slug="zanzibar-salary",
    )

    query._log_selected_evidence(
        evidence_package=EvidencePackage(["chunk-1"], ["chunk-1"], [item])
    )

    _assert_logged_without_content(logger, "evidence_package_selected")


@pytest.mark.asyncio
async def test_retrieval_log_omits_question_and_document_text(monkeypatch) -> None:
    logger = _RecordingLogger()
    monkeypatch.setattr(retrieval, "logger", logger)
    tenant_id, namespace_id = uuid4(), uuid4()

    async def dense(**_: object) -> list[RetrievedChunk]:
        return [
            RetrievedChunk(
                chunk_id="chunk-1",
                tenant_id=tenant_id,
                namespace_id=namespace_id,
                document_id=uuid4(),
                chunk_index=0,
                text=DOCUMENT_TEXT,
                score=0.9,
                rank=1,
                source="dense",
            )
        ]

    async def no_neighbours(**_: object) -> list[object]:
        return []

    monkeypatch.setattr(retrieval, "sparse_retrieve_chunks", no_neighbours)
    monkeypatch.setattr(retrieval, "dense_retrieve_chunks", dense)
    monkeypatch.setattr(retrieval, "_fetch_supporting_context_hits", no_neighbours)

    await retrieval.retrieve_hybrid_candidates(
        session=None,
        tenant_id=tenant_id,
        namespace_id=namespace_id,
        query_text=QUESTION,
    )

    _assert_logged_without_content(logger, "retrieval_results")


@pytest.mark.asyncio
async def test_external_fallback_failure_log_omits_the_question(monkeypatch) -> None:
    logger = _RecordingLogger()
    monkeypatch.setattr(external_fallback, "logger", logger)
    monkeypatch.setattr(
        external_fallback,
        "resolve_external_fallback_policy",
        lambda **_: SimpleNamespace(allowed=True, reason="allowed", source_provider="ddgs"),
    )

    async def failing_fetch(_: str) -> list[str]:
        raise external_fallback._FetchError(f"Timeout for https://ddgs.test/?q={QUESTION}")

    monkeypatch.setattr(external_fallback, "_fetch_duckduckgo_snippets", failing_fetch)

    await external_fallback.run_allowlisted_external_fallback(
        namespace=SimpleNamespace(),
        degraded_response=SimpleNamespace(),
        query_text=QUESTION,
    )

    _assert_logged_without_content(logger, "external_fallback_ddgs_failed")
