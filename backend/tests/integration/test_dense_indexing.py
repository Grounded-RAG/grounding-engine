"""Real MinIO/Qdrant regressions for cold-start dense indexing, without model calls."""

import asyncio
import json
from uuid import uuid4

from app.config import get_settings
from app.core.embeddings import build_dense_embedding
from app.core.qdrant_client import get_qdrant_client, search_dense_points
from app.core.storage import delete_object, upload_bytes
from app.pipeline.contracts import ChunkingConfig
from app.pipeline.orchestrator import build_chunk_manifest
from app.services.chunking import derive_chunk_manifest_key
from app.services.dense_indexing import dense_index_document
from app.services.ingestion import IngestionJobContext


def test_first_document_creates_vector_collection_and_reindex_replaces_old_points(
    monkeypatch, async_runner: asyncio.Runner,
) -> None:
    """A new collection must accept its first upload and remove stale points on reindex."""

    collection = f"core_check_{uuid4().hex}"
    monkeypatch.setenv("QDRANT_COLLECTION", collection)
    monkeypatch.setenv("EMBEDDING_BACKEND", "local_hash_v1")
    monkeypatch.setenv("DENSE_EMBEDDING_DIMENSIONS", "128")
    get_settings.cache_clear()
    context = IngestionJobContext(
        job_id=uuid4(), tenant_id=uuid4(), namespace_id=uuid4(), document_id=uuid4(),
        object_key=f"integration/{uuid4().hex}/source.txt", mime_type="text/plain",
        title="Synthetic indexing check", source_uri=None, attempt_count=1,
    )
    key = derive_chunk_manifest_key(context.object_key)
    vector_client = get_qdrant_client()

    async def scenario() -> None:
        for text in ["Mira completed the Aurora workshop.", "Mira completed the Boreal workshop."]:
            manifest = build_chunk_manifest(
                document_id=context.document_id, text=text, source_artifact_key="source.txt",
                config=ChunkingConfig(max_tokens=64, overlap_tokens=0),
            )
            await upload_bytes(key, json.dumps(manifest.to_payload()).encode(), content_type="application/json")
            result = await dense_index_document(context)
            assert result.points_indexed == 1
            assert vector_client.count(collection_name=collection, exact=True).count == 1
            hits = search_dense_points(
                query_vector=build_dense_embedding(text, dimensions=128),
                tenant_id=context.tenant_id, namespace_id=context.namespace_id, limit=5,
            )
            assert len(hits) == 1
            assert hits[0].payload["text"] == text

    try:
        assert not vector_client.collection_exists(collection)
        async_runner.run(scenario())
    finally:
        async_runner.run(delete_object(key))
        if vector_client.collection_exists(collection):
            vector_client.delete_collection(collection)
        get_settings.cache_clear()
