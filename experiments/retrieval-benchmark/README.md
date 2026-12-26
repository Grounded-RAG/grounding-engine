# Retrieval benchmark

Compares the application's search with basic RAG on two public BEIR datasets. It needs no
API key, Docker or running service. Run it before and after any change to search.

```bash
python -m pip install -r requirements.txt -r experiments/retrieval-benchmark/requirements.txt
cd experiments/retrieval-benchmark
python -m pytest -q test_run.py
python run.py nfcorpus scifact
```

Use Python 3.11 or 3.12. The first run downloads the datasets and a small open embedding
model, then embeds every passage, which took about ten minutes per dataset on a laptop CPU.
Later runs take about a minute per dataset. Add `--rerank` to include the local reranker,
which adds about six minutes per dataset.

## Baseline on `5efd95c`, 26 December 2026

nDCG@8, from 0 to 1, higher is better.

| System | SciFact | NFCorpus |
| --- | ---: | ---: |
| Simple hybrid (meaning + keyword) | 0.728 | 0.366 |
| Simple hybrid + local reranker | 0.700 | 0.367 |
| App standard, real embeddings, hybrid | 0.708 | 0.364 |
| App standard, real embeddings | 0.707 | 0.338 |
| Basic RAG | 0.707 | 0.338 |
| Keyword only (BM25) | 0.683 | 0.327 |
| App enterprise, real embeddings, no reranker | 0.169 | 0.168 |
| App standard, default settings | 0.073 | 0.045 |

## What keeps it fair

- Every system gets the same documents, the same application chunks and eight passages.
- The application rows run the real retrieval code against PostgreSQL.
- Basic RAG and the "real embeddings" rows share one model, `BAAI/bge-small-en-v1.5`.
- Relevance labels are used only for scoring.

## Limits

- It measures search, not written answers, refusals or cost.
- Vector search is exact and in memory instead of Qdrant.
- BEIR has no upload dates, so the Enterprise row uses random ones.
- Both datasets are short English scientific and health texts.
