"""Rebuild the search index after the embedding model or index layout changes.

It uses the chunks already in storage, so nobody has to upload a document again.
Stop the API and worker first: search is incomplete until the rebuild finishes.

Usage, from the backend directory:
    python -m scripts.reindex_documents            # show what would be rebuilt
    python -m scripts.reindex_documents --confirm  # delete the index and rebuild it
    python -m scripts.reindex_documents --confirm --pages  # also add PDF page numbers
"""

from __future__ import annotations

import argparse
import asyncio
import sys
import uuid

from sqlalchemy import select

from app.config import get_settings
from app.core.database import dispose_database, get_session_factory
from app.core.embeddings import embed_texts
from app.core.qdrant_client import get_qdrant_client
from app.models import Document, DocumentStatus
from app.services.chunking import chunk_extracted_document
from app.services.dense_indexing import dense_index_document
from app.services.extraction import extract_document_artifact
from app.services.ingestion import IngestionJobContext, IngestionProcessorError
from app.services.sparse_indexing import sparse_index_document


def _context(document: Document) -> IngestionJobContext:
    return IngestionJobContext(
        job_id=uuid.uuid4(),
        tenant_id=document.tenant_id,
        document_id=document.doc_id,
        namespace_id=document.namespace_id,
        object_key=document.object_key,
        mime_type=document.mime_type,
        title=document.title,
        source_uri=document.source_uri,
        attempt_count=1,
    )


async def _add_page_numbers(document: Document) -> None:
    """Read the stored PDF again, because older chunks do not record their pages."""

    context = _context(document)
    await extract_document_artifact(context)
    await chunk_extracted_document(context)
    async with get_session_factory()() as session:
        await sparse_index_document(session=session, context=context)
        await session.commit()


async def reindex_documents(*, confirm: bool, pages: bool = False) -> int:
    """Rebuild every indexed document and return how many failed."""

    async with get_session_factory()() as session:
        documents = (
            await session.scalars(
                select(Document).where(Document.status == DocumentStatus.INDEXED)
            )
        ).all()
    collection = get_settings().qdrant_collection
    print(f"{len(documents)} indexed documents, Qdrant collection '{collection}'.")
    if not confirm:
        print("Nothing changed. Add --confirm to delete this collection and rebuild it.")
        return 0

    # Prove that embedding works before deleting the only searchable copy.
    await embed_texts(["check"], purpose="document")
    if pages:
        # A failure here stops the run while the old index still works.
        for document in documents:
            if document.mime_type == "application/pdf":
                await _add_page_numbers(document)
    get_qdrant_client().delete_collection(collection)

    failed = 0
    for document in documents:
        try:
            result = await dense_index_document(_context(document))
            print(f"{document.doc_id}: {result.points_indexed} chunks")
        except IngestionProcessorError as exc:
            failed += 1
            print(f"{document.doc_id}: FAILED, {exc}", file=sys.stderr)
    print(f"Rebuilt {len(documents) - failed} of {len(documents)} documents.")
    return failed


async def main() -> int:
    parser = argparse.ArgumentParser(description="Rebuild the search index.")
    parser.add_argument("--confirm", action="store_true", help="delete and rebuild")
    parser.add_argument("--pages", action="store_true", help="add PDF page numbers")
    arguments = parser.parse_args()
    try:
        return await reindex_documents(
            confirm=arguments.confirm, pages=arguments.pages
        )
    finally:
        await dispose_database()


if __name__ == "__main__":
    sys.exit(1 if asyncio.run(main()) else 0)
