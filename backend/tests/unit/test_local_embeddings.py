"""Unit tests for the local embedding model, without loading it."""

from __future__ import annotations

import numpy as np
import pytest

from app.config import Settings
from app.core import embeddings, local_embeddings
from app.core.embeddings import EmbeddingError, embed_texts


class FakeModel:
    def __init__(self) -> None:
        self.calls: list[str] = []

    def embed(self, texts, *, batch_size):
        self.calls.append("document")
        return iter([np.ones(384, np.float32)] * len(texts))

    def query_embed(self, texts):
        self.calls.append("query")
        return iter([np.ones(384, np.float32)] * len(texts))


@pytest.fixture()
def model(monkeypatch) -> FakeModel:
    fake = FakeModel()
    use_settings(monkeypatch)
    monkeypatch.setattr(local_embeddings, "_dense_model", lambda: fake)
    return fake


def use_settings(monkeypatch, **overrides) -> None:
    settings = Settings(_env_file=None, **overrides)
    monkeypatch.setattr(embeddings, "get_settings", lambda: settings)
    monkeypatch.setattr(local_embeddings, "get_settings", lambda: settings)


@pytest.mark.asyncio()
async def test_default_backend_embeds_documents_and_questions_with_the_model(model) -> None:
    documents = await embed_texts(["one", "two"], purpose="document")
    question = await embed_texts(["three"], purpose="query")

    assert [item.text for item in documents] == ["one", "two"]
    assert len(question[0].vector) == 384
    assert model.calls == ["document", "query"]


@pytest.mark.asyncio()
async def test_wrong_vector_size_is_reported_instead_of_indexed(monkeypatch, model) -> None:
    use_settings(monkeypatch, dense_embedding_dimensions=128)
    with pytest.raises(EmbeddingError, match="DENSE_EMBEDDING_DIMENSIONS=384"):
        await embed_texts(["one"])


@pytest.mark.asyncio()
async def test_model_failure_never_falls_back_to_hash_vectors(monkeypatch, model) -> None:
    use_settings(monkeypatch, embedding_provider_fallback_enabled=True)

    def fail():
        raise OSError("model download failed")

    monkeypatch.setattr(local_embeddings, "_dense_model", fail)
    with pytest.raises(EmbeddingError, match="could not be used"):
        await embed_texts(["one"])


def test_missing_keyword_encoder_is_reported(monkeypatch) -> None:
    def fail():
        raise OSError("download failed")

    monkeypatch.setattr(local_embeddings, "_keyword_model", fail)
    with pytest.raises(EmbeddingError, match="keyword encoder"):
        local_embeddings.encode_keywords(["one"], purpose="query")
