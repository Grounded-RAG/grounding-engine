"""Local text encoders: a small open embedding model and BM25 keyword weights."""

from __future__ import annotations

from functools import lru_cache
from typing import TYPE_CHECKING

from qdrant_client.http import models as qdrant_models

from app.config import get_settings
from app.core.embeddings import DenseEmbedding, EmbeddingError, EmbeddingPurpose

if TYPE_CHECKING:
    from fastembed import SparseTextEmbedding, TextEmbedding

DENSE_MODEL = "BAAI/bge-small-en-v1.5"
DENSE_DIMENSIONS = 384
KEYWORD_MODEL = "Qdrant/bm25"
# Small batches keep memory low while a long document is indexed.
BATCH_SIZE = 16


@lru_cache
def _dense_model() -> TextEmbedding:
    from fastembed import TextEmbedding

    return TextEmbedding(DENSE_MODEL)


@lru_cache
def _keyword_model() -> SparseTextEmbedding:
    from fastembed import SparseTextEmbedding

    return SparseTextEmbedding(KEYWORD_MODEL)


def encode_keywords(
    texts: list[str],
    *,
    purpose: EmbeddingPurpose,
) -> list[qdrant_models.SparseVector]:
    """Return BM25 term weights. Qdrant adds how rare each word is when it searches."""

    try:
        model = _keyword_model()
        encoded = model.query_embed(texts) if purpose == "query" else model.embed(texts)
        return [
            qdrant_models.SparseVector(
                indices=item.indices.tolist(), values=item.values.tolist()
            )
            for item in encoded
        ]
    except Exception as exc:
        raise EmbeddingError("The keyword encoder could not be used.") from exc


def embed_texts_local(
    texts: list[str],
    *,
    purpose: EmbeddingPurpose = "generic",
) -> list[DenseEmbedding]:
    """Embed texts on the CPU. The first call loads, and if needed downloads, the model."""

    configured = get_settings().dense_embedding_dimensions
    if configured != DENSE_DIMENSIONS:
        raise EmbeddingError(
            f"EMBEDDING_BACKEND=local_bge_small_v1 needs DENSE_EMBEDDING_DIMENSIONS="
            f"{DENSE_DIMENSIONS}, got {configured}."
        )
    if any(not text.strip() for text in texts):
        raise EmbeddingError("Cannot embed empty text.")

    try:
        model = _dense_model()
        vectors = (
            model.query_embed(texts)
            if purpose == "query"
            else model.embed(texts, batch_size=BATCH_SIZE)
        )
        return [
            DenseEmbedding(text=text, vector=vector.tolist())
            for text, vector in zip(texts, vectors, strict=True)
        ]
    except Exception as exc:
        raise EmbeddingError("The local embedding model could not be used.") from exc
