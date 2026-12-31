"""Search checks with default settings, the real local models and a real Qdrant."""

import asyncio
import json
from types import SimpleNamespace
from uuid import UUID, uuid4

import pytest

from app.config import Settings, get_settings
from app.core.qdrant_client import get_qdrant_client
from app.models import ExecutionTier
from app.pipeline.contracts import ChunkingConfig
from app.pipeline.orchestrator import build_chunk_manifest
from app.services.dense_indexing import dense_index_document
from app.services.ingestion import IngestionJobContext
from app.services.retrieval import retrieve_hybrid_candidates

DOCUMENTS = {
    "leave": "Employees receive twenty-five days of paid vacation each year.",
    "pump": "Fault ZX-4417 is raised when the coolant pump loses pressure.",
    "valve": "Fault ZX-4418 is raised when the intake valve stays open.",
    "expenses": "Travel costs are reimbursed within thirty days of a claim.",
}
NO_NEIGHBOURS = SimpleNamespace(scalars=lambda: [])


@pytest.fixture()
def search(monkeypatch, async_runner: asyncio.Runner):
    """Index DOCUMENTS for one tenant and return a function that searches them."""

    settings = Settings(
        _env_file=None,
        qdrant_url=get_settings().qdrant_url,
        qdrant_collection=f"search_check_{uuid4().hex}",
        enterprise_reranker_backend="disabled",
    )
    for module in ("core.embeddings", "core.qdrant_client", "services.dense_indexing",
                   "services.retrieval"):
        monkeypatch.setattr(f"app.{module}.get_settings", lambda: settings)
    tenant_id, namespace_id = uuid4(), uuid4()
    names: dict[UUID, str] = {}

    async def index(owner: UUID, name: str, text: str) -> None:
        document_id = uuid4()
        names[document_id] = name
        manifest = build_chunk_manifest(
            document_id=document_id, text=text, source_artifact_key="source.txt",
            config=ChunkingConfig(max_tokens=64, overlap_tokens=0),
        )

        async def download(key: str) -> bytes:
            return json.dumps(manifest.to_payload()).encode()

        monkeypatch.setattr("app.services.dense_indexing.download_bytes", download)
        await dense_index_document(IngestionJobContext(
            job_id=uuid4(), tenant_id=owner, namespace_id=namespace_id, document_id=document_id,
            object_key=f"check/{name}.txt", mime_type="text/plain", title=name,
            source_uri=None, attempt_count=1,
        ))

    async def index_all() -> None:
        for name, text in DOCUMENTS.items():
            await index(tenant_id, name, text)
        await index(uuid4(), "other tenant", DOCUMENTS["pump"])

    class Session:
        async def execute(self, statement, params=None):
            return NO_NEIGHBOURS

    def run(question: str, tier: ExecutionTier = ExecutionTier.STANDARD):
        bundle = async_runner.run(retrieve_hybrid_candidates(
            session=Session(), tenant_id=tenant_id, namespace_id=namespace_id,
            query_text=question, execution_tier=tier,
        ))
        return bundle, [names[hit.document_id] for hit in bundle.fused_hits]

    try:
        async_runner.run(index_all())
        yield run
    finally:
        get_qdrant_client().delete_collection(settings.qdrant_collection)


def test_question_finds_a_passage_that_shares_no_words(search) -> None:
    _, found = search("How much holiday do staff get?")
    assert found[0] == "leave"


def test_keyword_search_does_not_need_every_question_word(search) -> None:
    bundle, found = search("Which machine problem makes the controller report ZX-4417?")
    assert bundle.sparse_hits[0].text == DOCUMENTS["pump"]
    assert found[0] == "pump"


def test_enterprise_keeps_the_most_relevant_passage_first(search) -> None:
    _, found = search("How much holiday do staff get?", ExecutionTier.ENTERPRISE)
    assert found[0] == "leave"


def test_search_never_returns_another_tenants_passages(search) -> None:
    _, found = search("coolant pump ZX-4417")
    assert "other tenant" not in found


def test_question_with_only_common_words_still_searches_by_meaning(search) -> None:
    bundle, found = search("what is it")
    assert bundle.sparse_hits == []
    assert found
