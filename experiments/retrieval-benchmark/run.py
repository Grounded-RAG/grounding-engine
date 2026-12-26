"""Compare the application's retrieval with basic RAG on public BEIR datasets.

Every system gets the same documents, the application's own chunks and the same
passage budget. The application rows run the real `retrieve_hybrid_candidates`
against PostgreSQL. Only three things are replaced: the embedding call, the
vector database call (exact search in memory) and the document dates (random,
because BEIR has none). Relevance labels are used only by `score_ranking`.
"""

from __future__ import annotations

import argparse
import asyncio
import csv
import io
import json
import math
import random
import re
import sys
import urllib.request
import uuid
import zipfile
from datetime import datetime, timedelta, timezone
from pathlib import Path
from types import SimpleNamespace

import numpy as np

HERE = Path(__file__).resolve().parent
sys.path.insert(0, str(HERE.parents[1] / "backend"))

CACHE = HERE / ".cache"
DATASET_URL = "https://public.ukp.informatik.tu-darmstadt.de/thakur/BEIR/datasets/{}.zip"
EMBEDDING_MODEL = "BAAI/bge-small-en-v1.5"
RERANKER_MODEL = "Xenova/ms-marco-MiniLM-L-6-v2"
BASELINE = "basic RAG"
PASSAGE_BUDGET = 8
CANDIDATES = 32
TENANT_ID, NAMESPACE_ID = uuid.UUID(int=1), uuid.UUID(int=2)
STOP_WORDS = frozenset(
    "a an and are as at be by for from has have how in is it its of on or that the this "
    "to was were what when where which who why will with do does did can i".split()
)


def score_ranking(document_ids: list[str], relevant: dict[str, int]) -> dict[str, float]:
    """Score one ranked list of documents against the labelled relevant ones."""

    ranked = list(dict.fromkeys(document_ids))

    def gain(grades: list[int]) -> float:
        return sum((2**g - 1) / math.log2(i + 2) for i, g in enumerate(grades))

    ideal = sorted(relevant.values(), reverse=True)[:PASSAGE_BUDGET]
    found = [d for d in ranked if d in relevant]
    return {
        "ndcg": gain([relevant.get(d, 0) for d in ranked]) / gain(ideal),
        "recall": len(found) / len(relevant),
        "hit": float(bool(found)),
    }


def reciprocal_rank_fusion(*rankings: list[str], k: int = 60) -> list[str]:
    scores: dict[str, float] = {}
    for ranking in rankings:
        for rank, item in enumerate(ranking, start=1):
            scores[item] = scores.get(item, 0.0) + 1 / (k + rank)
    return sorted(scores, key=lambda item: -scores[item])


def load_dataset(name: str):
    archive = CACHE / f"{name}.zip"
    if not archive.exists():
        CACHE.mkdir(exist_ok=True)
        with urllib.request.urlopen(DATASET_URL.format(name), timeout=120) as response:
            archive.write_bytes(response.read())
    with zipfile.ZipFile(archive) as z:

        def lines(path: str):
            return io.TextIOWrapper(z.open(f"{name}/{path}"), encoding="utf-8")

        documents = {}
        for line in lines("corpus.jsonl"):
            row = json.loads(line)
            text = f"{row.get('title', '')}\n{row['text']}".strip()
            if text:
                documents[row["_id"]] = text
        labels: dict[str, dict[str, int]] = {}
        for row in csv.DictReader(lines("qrels/test.tsv"), delimiter="\t"):
            if int(row["score"]) > 0:
                labels.setdefault(row["query-id"], {})[row["corpus-id"]] = int(row["score"])
        questions = {}
        for line in lines("queries.jsonl"):
            row = json.loads(line)
            if row["_id"] in labels:
                questions[row["_id"]] = row["text"]
    return documents, questions, labels


def chunk_documents(name: str, documents: dict[str, str]) -> list[tuple[str, uuid.UUID, object]]:
    from app.pipeline.contracts import ChunkingConfig
    from app.pipeline.orchestrator import build_chunk_manifest

    config = ChunkingConfig(
        max_tokens=256, overlap_tokens=40, strategy="deterministic_token_window_v1"
    )
    chunks = []
    for source_id, text in documents.items():
        document_id = uuid.uuid5(uuid.NAMESPACE_URL, name + source_id)
        manifest = build_chunk_manifest(
            document_id=document_id, text=text, source_artifact_key="benchmark", config=config
        )
        chunks += [(source_id, document_id, chunk) for chunk in manifest.chunks]
    return chunks


def model_vectors(name: str, texts: list[str], questions: list[str]):
    """Embed with a small open model, cached because a CPU needs about ten minutes."""

    path = CACHE / f"{name}-embeddings.npz"
    if not path.exists():
        from fastembed import TextEmbedding

        model = TextEmbedding(EMBEDDING_MODEL, cache_dir=str(CACHE / "models"))
        # Embedding similar lengths together avoids padding; the vectors are unchanged.
        order = sorted(range(len(texts)), key=lambda i: len(texts[i]))
        passages = np.zeros((len(texts), 384), np.float32)
        vectors = model.embed([texts[i] for i in order], batch_size=16)
        for position, vector in zip(order, vectors):
            passages[position] = vector
        np.savez(path, E=passages, Q=np.array(list(model.query_embed(questions)), np.float32))
    saved = np.load(path)
    if len(saved["E"]) != len(texts) or len(saved["Q"]) != len(questions):
        raise ValueError(f"{path} does not match the current chunks; delete it and rerun.")
    return saved["E"], saved["Q"]


def hash_vectors(texts: list[str], questions: list[str]):
    """The application's default embedding backend."""

    from app.core.embeddings import build_dense_embedding

    return tuple(
        np.array([build_dense_embedding(t, dimensions=128) for t in group], np.float32)
        for group in (texts, questions)
    )


def nearest(passages: np.ndarray, question: np.ndarray, limit: int) -> list[tuple[int, float]]:
    similarity = passages @ question
    top = np.argpartition(-similarity, limit)[:limit]
    top = top[np.argsort(-similarity[top], kind="stable")]
    return [(int(i), float(similarity[i])) for i in top]


def keyword_rankings(chunks, questions: dict[str, str]) -> dict[str, list[str]]:
    import Stemmer
    from rank_bm25 import BM25Okapi

    stemmer = Stemmer.Stemmer("english")

    def tokens(text: str) -> list[str]:
        words = re.findall(r"\w+", text.lower())
        return stemmer.stemWords([w for w in words if w not in STOP_WORDS])

    index = BM25Okapi([tokens(chunk.text) for _, _, chunk in chunks])
    rankings = {}
    for question_id, question in questions.items():
        scores = index.get_scores(tokens(question))
        best = np.argsort(-scores, kind="stable")[:CANDIDATES]
        rankings[question_id] = [chunks[i][2].chunk_id for i in best if scores[i] > 0]
    return rankings


def rerank(chunks, questions: dict[str, str], rankings: dict[str, list[str]]):
    from fastembed.rerank.cross_encoder import TextCrossEncoder

    texts = {chunk.chunk_id: chunk.text for _, _, chunk in chunks}
    model = TextCrossEncoder(RERANKER_MODEL, cache_dir=str(CACHE / "models"))
    result = {}
    for question_id, ranking in rankings.items():
        pool = ranking[:20]
        scores = model.rerank(questions[question_id], [texts[c] for c in pool], batch_size=20)
        result[question_id] = [c for _, c in sorted(zip(scores, pool), key=lambda x: -x[0])]
    return result


async def index_chunks(engine, chunks) -> None:
    """Load a disposable database with the application's own chunk table."""

    from app.models import DocumentChunkRecord
    from sqlalchemy import insert, text
    from sqlalchemy.dialects import postgresql
    from sqlalchemy.schema import CreateTable

    table = CreateTable(DocumentChunkRecord.__table__, include_foreign_key_constraints=[])
    columns = (
        "chunk_id chunk_index section_title section_slug chunk_role starts_with_heading "
        "is_list_block token_count character_count start_token end_token"
    ).split()
    rows = [
        {
            **{column: getattr(chunk, column) for column in columns},
            "chunk_text": chunk.text,
            "tenant_id": TENANT_ID,
            "namespace_id": NAMESPACE_ID,
            "doc_id": document_id,
        }
        for _, document_id, chunk in chunks
    ]
    async with engine.begin() as connection:
        await connection.execute(text("drop table if exists document_chunks"))
        ddl = str(table.compile(dialect=postgresql.dialect())).replace(":", "\\:")
        await connection.execute(text(ddl))
        await connection.execute(
            text("create index on document_chunks using gin (search_vector)")
        )
        for start in range(0, len(rows), 1000):
            await connection.execute(insert(DocumentChunkRecord), rows[start : start + 1000])


async def application_rankings(
    engine, chunks, questions, passages, question_vectors, *, tier: str, **overrides
) -> dict[str, list[str]]:
    """Run the application's retrieval with explicit settings, ignoring any .env file."""

    from app.config import Settings
    from app.core.embeddings import DenseEmbedding
    from app.models import ExecutionTier
    from app.services import retrieval
    from sqlalchemy.ext.asyncio import AsyncSession

    vector_by_question = dict(zip(questions.values(), question_vectors))
    rng = random.Random(7)
    start = datetime(2026, 1, 1, tzinfo=timezone.utc)
    dates = {
        document_id: start + timedelta(minutes=rng.randrange(500_000))
        for document_id in sorted({document_id for _, document_id, _ in chunks})
    }

    async def embed_texts(texts, *, purpose="generic"):
        return [DenseEmbedding(text=t, vector=vector_by_question[t]) for t in texts]

    def search_dense_points(*, query_vector, tenant_id, namespace_id, limit):
        points = []
        for position, similarity in nearest(passages, query_vector, limit):
            _, document_id, chunk = chunks[position]
            payload = {
                "chunk_id": chunk.chunk_id,
                "tenant_id": tenant_id,
                "namespace_id": namespace_id,
                "document_id": document_id,
                "chunk_index": chunk.chunk_index,
                "text": chunk.text,
            }
            points.append(SimpleNamespace(score=similarity, payload=payload))
        return points

    async def document_dates(*, document_ids, **_):
        return {document_id: dates[document_id] for document_id in document_ids}

    settings = Settings(_env_file=None, enterprise_reranker_backend="stub", **overrides)
    silent = SimpleNamespace(**dict.fromkeys(("debug", "info"), lambda *a, **k: None))
    silent.warning = print
    retrieval.get_settings = lambda: settings
    retrieval.embed_texts = embed_texts
    retrieval.search_dense_points = search_dense_points
    retrieval._fetch_document_freshness_metadata = document_dates
    retrieval.logger = silent

    rankings = {}
    async with AsyncSession(engine) as session:
        for question_id, question in questions.items():
            bundle = await retrieval.retrieve_hybrid_candidates(
                session=session,
                tenant_id=TENANT_ID,
                namespace_id=NAMESPACE_ID,
                query_text=question,
                execution_tier=ExecutionTier(tier),
            )
            rankings[question_id] = [hit.chunk_id for hit in bundle.fused_hits]
    return rankings


async def rank_everything(name: str, *, with_reranker: bool):
    import pgserver
    from sqlalchemy.ext.asyncio import create_async_engine

    documents, questions, labels = load_dataset(name)
    chunks = chunk_documents(name, documents)
    texts, asked = [chunk.text for _, _, chunk in chunks], list(questions.values())
    print(f"{name}: {len(documents)} documents, {len(chunks)} chunks, {len(asked)} questions")
    default, real = hash_vectors(texts, asked), model_vectors(name, texts, asked)

    url = pgserver.get_server(CACHE / "postgres").get_uri()
    engine = create_async_engine(url.replace("postgresql://", "postgresql+asyncpg://"))
    try:
        await index_chunks(engine, chunks)

        async def app(vectors, tier="standard", **overrides):
            return await application_rankings(
                engine, chunks, questions, *vectors, tier=tier, **overrides
            )

        systems = {
            "app standard, default settings": await app(default),
            "app standard, real embeddings": await app(real),
            "app standard, real embeddings, hybrid": await app(real, retrieval_mode="hybrid"),
            "app enterprise, real embeddings, no reranker": await app(real, tier="enterprise"),
        }
    finally:
        await engine.dispose()

    dense = {
        question_id: [chunks[i][2].chunk_id for i, _ in nearest(real[0], vector, CANDIDATES)]
        for question_id, vector in zip(questions, real[1])
    }
    keyword = keyword_rankings(chunks, questions)
    hybrid = {q: reciprocal_rank_fusion(dense[q], keyword[q]) for q in questions}
    systems |= {BASELINE: dense, "keyword only (BM25)": keyword, "simple hybrid": hybrid}
    if with_reranker:
        systems["simple hybrid + local reranker"] = rerank(chunks, questions, hybrid)

    source = {chunk.chunk_id: source_id for source_id, _, chunk in chunks}
    return {
        system: [
            score_ranking([source[c] for c in ranking[q][:PASSAGE_BUDGET]], labels[q])
            for q in questions
        ]
        for system, ranking in systems.items()
    }


def print_report(results: dict[str, list[dict[str, float]]]) -> None:
    ndcg = {system: np.array([s["ndcg"] for s in scores]) for system, scores in results.items()}
    count = len(ndcg[BASELINE])
    samples = np.random.default_rng(0).integers(0, count, (4000, count))
    print("| System | nDCG@8 | Recall@8 | Hit@8 | nDCG vs basic RAG (95% interval) |")
    print("| --- | ---: | ---: | ---: | --- |")
    for system in sorted(results, key=lambda s: -ndcg[s].mean()):
        change = ndcg[system] - ndcg[BASELINE]
        low, high = np.percentile(change[samples].mean(axis=1), [2.5, 97.5])
        recall, hit = (np.mean([s[m] for s in results[system]]) for m in ("recall", "hit"))
        print(
            f"| {system} | {ndcg[system].mean():.3f} | {recall:.3f} | {hit:.3f} "
            f"| {change.mean():+.3f} ({low:+.3f} to {high:+.3f}) |"
        )


def main() -> None:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("datasets", nargs="+", choices=["scifact", "nfcorpus"])
    parser.add_argument("--rerank", action="store_true", help="adds about six minutes each")
    arguments = parser.parse_args()
    for name in arguments.datasets:
        print_report(asyncio.run(rank_everything(name, with_reranker=arguments.rerank)))


if __name__ == "__main__":
    main()
