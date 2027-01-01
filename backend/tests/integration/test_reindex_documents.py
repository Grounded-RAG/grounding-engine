"""Rebuilding an index made by an older version, with a real Qdrant."""

import asyncio
import json
from types import SimpleNamespace
from uuid import uuid4

import pytest
from qdrant_client.http.models import Distance, VectorParams

from app.config import Settings, get_settings
from app.core.embeddings import EmbeddingError
from app.core.qdrant_client import get_qdrant_client
from app.core.storage import StorageError
from app.pipeline.contracts import ChunkingConfig
from app.pipeline.orchestrator import build_chunk_manifest
from app.services.ingestion import IngestionProcessorError
from scripts import reindex_documents as script


@pytest.fixture()
def old_index(monkeypatch):
    """Create a 128-number collection and two stored documents, one without chunks."""

    settings = Settings(
        _env_file=None,
        qdrant_url=get_settings().qdrant_url,
        qdrant_collection=f"reindex_check_{uuid4().hex}",
    )
    for module in ("app.core.embeddings", "app.core.qdrant_client", "app.core.local_embeddings",
                   "app.services.dense_indexing", "scripts.reindex_documents"):
        monkeypatch.setattr(f"{module}.get_settings", lambda: settings)
    documents = [
        SimpleNamespace(
            doc_id=uuid4(), tenant_id=uuid4(), namespace_id=uuid4(), object_key=key,
            mime_type="text/plain", title=None, source_uri=None,
        )
        for key in ("kept/source.txt", "missing/source.txt")
    ]

    class Session:
        async def __aenter__(self):
            return self

        async def __aexit__(self, *args):
            return None

        async def scalars(self, statement):
            return SimpleNamespace(all=lambda: documents)

    async def download(key: str) -> bytes:
        if key.startswith("missing/"):
            raise StorageError("not found")
        manifest = build_chunk_manifest(
            document_id=documents[0].doc_id, text="The pump lost pressure.",
            source_artifact_key="source.txt",
            config=ChunkingConfig(max_tokens=64, overlap_tokens=0),
        )
        return json.dumps(manifest.to_payload()).encode()

    monkeypatch.setattr(script, "get_session_factory", lambda: Session)
    monkeypatch.setattr("app.services.dense_indexing.download_bytes", download)
    client, collection = get_qdrant_client(), settings.qdrant_collection
    client.create_collection(
        collection, vectors_config=VectorParams(size=128, distance=Distance.COSINE)
    )

    def vector_size() -> int:
        return client.get_collection(collection).config.params.vectors.size

    yield SimpleNamespace(
        client=client, collection=collection, vector_size=vector_size, documents=documents
    )
    client.delete_collection(collection)


def test_preview_changes_nothing(old_index) -> None:
    assert asyncio.run(script.reindex_documents(confirm=False)) == 0
    assert old_index.vector_size() == 128


def test_old_index_is_kept_when_embedding_does_not_work(old_index, monkeypatch) -> None:
    async def fail(*args, **kwargs):
        raise EmbeddingError("model missing")

    monkeypatch.setattr(script, "embed_texts", fail)
    with pytest.raises(EmbeddingError):
        asyncio.run(script.reindex_documents(confirm=True))
    assert old_index.vector_size() == 128


def test_rebuild_replaces_the_index_and_counts_failures(old_index) -> None:
    assert asyncio.run(script.reindex_documents(confirm=True)) == 1
    assert old_index.vector_size() == 384
    assert old_index.client.count(old_index.collection, exact=True).count == 1


def test_pages_are_added_to_pdfs_before_the_old_index_is_deleted(
    old_index, monkeypatch
) -> None:
    old_index.documents[0].mime_type = "application/pdf"
    refreshed = []

    async def refresh(document) -> None:
        assert old_index.vector_size() == 128
        refreshed.append(document.doc_id)

    monkeypatch.setattr(script, "_add_page_numbers", refresh)
    asyncio.run(script.reindex_documents(confirm=True, pages=True))
    assert refreshed == [old_index.documents[0].doc_id]
    assert old_index.vector_size() == 384


def test_old_index_is_kept_when_a_stored_pdf_cannot_be_read(
    old_index, monkeypatch
) -> None:
    old_index.documents[0].mime_type = "application/pdf"

    async def fail(document) -> None:
        raise IngestionProcessorError("SOURCE_DOWNLOAD_FAILED", "missing")

    monkeypatch.setattr(script, "_add_page_numbers", fail)
    with pytest.raises(IngestionProcessorError):
        asyncio.run(script.reindex_documents(confirm=True, pages=True))
    assert old_index.vector_size() == 128
