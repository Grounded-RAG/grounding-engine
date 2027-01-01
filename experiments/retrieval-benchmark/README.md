# Retrieval benchmark

Compares the application's search with basic RAG on two public BEIR datasets. It needs a
running Qdrant (`docker compose up -d qdrant`) but no API key. It uses its own temporary
collection. Run it before and after any change to search.

```bash
python -m pip install -r requirements.txt -r experiments/retrieval-benchmark/requirements.txt
cd experiments/retrieval-benchmark
python -m pytest -q test_run.py
python run.py nfcorpus scifact
```

Use Python 3.11 or 3.12. The first run downloads the datasets and a small open embedding
model, then embeds every passage, which took about ten minutes per dataset on a laptop CPU.
Later runs take about two minutes per dataset. Add `--rerank` to include the local reranker,
which adds about six minutes per dataset.

## Results, 31 December 2026

nDCG@8, from 0 to 1, higher is better. "Before" is commit `5efd95c`.

| System | SciFact before | SciFact now | NFCorpus before | NFCorpus now |
| --- | ---: | ---: | ---: | ---: |
| App standard, default settings | 0.073 | 0.726 | 0.045 | 0.365 |
| App enterprise, no reranker | 0.169 | 0.726 | 0.168 | 0.365 |
| Basic RAG | 0.707 | 0.707 | 0.338 | 0.338 |
| Simple hybrid (meaning + keyword) | 0.728 | 0.728 | 0.366 | 0.366 |
| Simple hybrid + local reranker | 0.700 | not rerun | 0.367 | not rerun |
| Keyword only (BM25) | 0.683 | 0.683 | 0.327 | 0.327 |

The app's gain over basic RAG is +0.027 on NFCorpus (95% interval +0.013 to +0.041) and
+0.019 on SciFact (-0.004 to +0.043). The SciFact gain could still be chance. The old
Enterprise row was measured with real embeddings, not with the defaults of that time.

## What keeps it fair

- Every system gets the same documents, the same application chunks and eight passages.
- The application rows run the real retrieval code against PostgreSQL and Qdrant.
- Basic RAG and the application share one model, `BAAI/bge-small-en-v1.5`.
- Relevance labels are used only for scoring.

## Limits

- It measures search, not written answers, refusals or cost.
- Both datasets are short English scientific and health texts.
