"""Opt-in live, free-only OpenRouter check; no inference occurs on import."""
from __future__ import annotations

import argparse
import asyncio
import hashlib
import io
import json
import os
import re
import secrets
import time
import urllib.error
import urllib.request
from decimal import Decimal
from pathlib import Path
from urllib.parse import urlparse
from uuid import UUID, uuid4

import httpx
from dotenv import dotenv_values

HERE = Path(__file__).resolve().parent
ROOT = HERE.parents[1]
MODELS = ["baidu/ernie-5.5-flash-preview:free", "liquid/lfm-3-1.7b:free"]
ENDPOINT = "https://openrouter.ai/api/v1/chat/completions"


class SharedPoolRateLimit(RuntimeError):
    """A temporary upstream free-provider limit, distinct from account quota."""


class FreeOnlyTransport:
    """Audit genuine HTTP responses and cap price, rate, and total attempts."""

    def __init__(self, opener, output: Path, models: list[str], limit: int = 40):
        self.opener = opener
        self.output = output
        self.models = set(models)
        self.limit = limit
        self.count = 0
        self.last_start = 0.0
        self.calls: list[dict] = []
        self.label = "setup"
        self.stop_reason: str | None = None

    def __call__(self, request, *, timeout=90):
        for attempt in range(2):
            try:
                return self._attempt(request, timeout=timeout)
            except SharedPoolRateLimit:
                if attempt:
                    raise
                time.sleep(4)
        raise AssertionError("unreachable")

    def _attempt(self, request, *, timeout=90):
        if self.stop_reason:
            raise RuntimeError(self.stop_reason)
        if request.full_url != ENDPOINT or request.get_method() != "POST":
            raise RuntimeError("Evaluation transport permits only OpenRouter chat completions.")
        payload = json.loads(request.data)
        model = payload.get("model", "")
        if model not in self.models or not model.endswith(":free") or "models" in payload or "plugins" in payload:
            raise RuntimeError("Refused a model, fallback list, or plugin outside the free-only test.")
        if self.count >= self.limit:
            self.stop_reason = "Provider attempt budget exhausted."
            raise RuntimeError(self.stop_reason)
        payload["provider"] = {"max_price": {"prompt": 0, "completion": 0, "request": 0}, "allow_fallbacks": False}
        payload["max_tokens"] = 1536
        payload["temperature"] = 0
        if model.startswith("nvidia/nemotron-3-ultra"):
            payload["reasoning"] = {"effort": "low", "exclude": True}
        request.data = json.dumps(payload).encode()
        time.sleep(max(0, 4 - (time.monotonic() - self.last_start)))
        self.last_start = time.monotonic()
        self.count += 1
        record = {"attempt": self.count, "label": self.label, "requested_model": model, "request": payload}
        try:
            with self.opener(request, timeout=min(timeout, 90)) as response:
                body = response.read()
            data = json.loads(body)
            cost = data.get("usage", {}).get("cost")
            record.update(response=data, latency_seconds=round(time.monotonic() - self.last_start, 3))
            if cost is None or Decimal(str(cost)) != 0:
                self.stop_reason = "Stopped: provider cost was missing or nonzero."
                raise RuntimeError(self.stop_reason)
            return io.BytesIO(body)  # Exact live response bytes, with no fabricated answer.
        except urllib.error.HTTPError as exc:
            detail = exc.read().decode("utf-8", errors="replace")
            token = request.get_header("Authorization", "").removeprefix("Bearer ")
            if token:
                detail = detail.replace(token, "[REDACTED]")
            record.update(http_status=exc.code, error="OpenRouter HTTP error", error_detail=detail[:4000], retry_after=exc.headers.get("Retry-After") if exc.headers else None)
            try:
                metadata = json.loads(detail).get("error", {}).get("metadata", {})
            except (ValueError, AttributeError):
                metadata = {}
            if exc.code == 429 and metadata.get("limit_source") == "upstream_provider_shared_pool":
                raise SharedPoolRateLimit("Temporary upstream shared free-provider rate limit.") from exc
            if exc.code in {401, 402, 403, 429}:
                self.stop_reason = f"Stopped after OpenRouter authorization/quota status {exc.code}."
                raise RuntimeError(self.stop_reason) from exc
            raise
        finally:
            self.calls.append(record)
            with self.output.open("a") as handle:
                handle.write(json.dumps(record) + "\n")


def score(case: dict, answer: str, cited_sources: set[str], quotes_valid: bool) -> dict:
    correct = bool(re.search(case["answer_pattern"], answer, re.I))
    if case.get("forbid_pattern") and re.search(case["forbid_pattern"], answer, re.I):
        correct = False
    chain = set(case["sources"]) <= cited_sources
    return {"answer_correct": correct, "source_chain_complete": chain,
            "quotes_valid": quotes_valid, "fully_supported": correct and chain and quotes_valid}


def setup_environment(key: str) -> None:
    profile = {
        "GENERATOR_BACKEND": "openai_compatible_v1", "OPENAI_API_KEY": key,
        "OPENAI_BASE_URL": "https://openrouter.ai/api/v1", "OPENAI_MODEL": MODELS[0],
        "OPENAI_TIMEOUT_SECONDS": "90", "PROVIDER_MAX_RETRIES": "1",
        "EMBEDDING_BACKEND": "local_hash_v1", "DENSE_EMBEDDING_DIMENSIONS": "128",
        "EMBEDDING_PROVIDER_FALLBACK_ENABLED": "false", "GEMINI_API_KEY": "",
        "ENTERPRISE_RERANKER_BACKEND": "stub", "RETRIEVAL_MODE": "dense_only",
        "QDRANT_COLLECTION": "grounded_chunks", "QDRANT_URL": "http://localhost:6333",
        "DATABASE_URL": "postgresql+asyncpg://grounded:grounded@localhost:5433/grounded",
        "REDIS_URL": "redis://localhost:6379/1", "S3_ENDPOINT_URL": "http://localhost:9000",
        "S3_SECURE": "false", "RESEND_API_KEY": "", "LOG_LEVEL": "ERROR",
    }
    os.environ.update(profile)


async def run(output: Path, key: str) -> None:
    setup_environment(key)
    from sqlalchemy import select
    from app.config import get_settings
    from app.core.database import get_session_factory
    from app.core.openai_generator import _build_system_prompt, _build_user_prompt, _parse_generation_payload
    from app.main import create_app
    from app.models.document_chunk import DocumentChunkRecord
    from app.models.query_trace import QueryTrace
    from app.pipeline.contracts import EvidenceItem, EvidencePackage
    from app.services.generation import _provider_validation_error
    from app.pipeline.contracts import GroundedAnswerDraft

    get_settings.cache_clear()
    catalog = httpx.get("https://openrouter.ai/api/v1/models", timeout=25, trust_env=False).json()["data"]
    selected = [m for m in catalog if m["id"] in MODELS]
    if len(selected) != len(MODELS) or any(Decimal(m["pricing"][p]) != 0 for m in selected for p in ("prompt", "completion")):
        raise RuntimeError("Pinned models are absent or not currently free; no inference sent.")
    (output / "models.json").write_text(json.dumps(selected, indent=2))
    cases = json.loads((HERE / "cases.json").read_text())
    docs = {p.name: p.read_text() for p in sorted((HERE / "documents").glob("*.txt"))}
    summary = {"kind": "authored free-OpenRouter capability check; not LoCoMo", "models": MODELS,
               "embeddings": "local_hash_v1", "retrieval_mode": "dense_only", "results": [],
               "document_sha256": {name: hashlib.sha256(text.encode()).hexdigest() for name, text in docs.items()}}
    saved_opener = urllib.request.urlopen
    prior_attempts = sum(1 for path in (HERE / "results").rglob("*.jsonl")
                         for line in path.read_text().splitlines()
                         if "requested_model" in json.loads(line))
    summary["prior_provider_attempts"] = prior_attempts
    guard = FreeOnlyTransport(saved_opener, output / "provider_calls.jsonl", MODELS, limit=max(0, 40 - prior_attempts))
    urllib.request.urlopen = guard

    async def checked(client, method: str, path: str, **kwargs):
        response = await client.request(method, path, **kwargs)
        response.raise_for_status()
        return response, response.json()

    try:
        app = create_app()
        async with app.router.lifespan_context(app):
            async with httpx.AsyncClient(transport=httpx.ASGITransport(app=app), base_url="http://local-eval", timeout=200) as client:
                _, auth = await checked(client, "POST", "/v1/auth/email/sign-up", json={
                    "email": f"free-eval-{uuid4().hex}@example.test", "password": secrets.token_urlsafe(24),
                    "full_name": "Free Model Evaluation", "workspace_name": "Free model reasoning"})
                client.headers["X-API-Key"] = auth["api_key"]
                _, dataset = await checked(client, "POST", "/v1/datasets", json={"workspace_id": auth["workspace_id"],
                    "name": "Fictional operations records — free model evaluation", "allow_web_fallback": False,
                    "allow_internal_model_retrieval": False})
                dataset_id = dataset["dataset_id"]
                mapping = {}
                for name, text in docs.items():
                    _, uploaded = await checked(client, "POST", f"/v1/datasets/{dataset_id}/upload", data={"title": name}, files={"file": (name, text.encode(), "text/plain")})
                    mapping[uploaded["document_id"]] = name
                    deadline = time.monotonic() + 90
                    while True:
                        _, job = await checked(client, "GET", f"/v1/ingestion-jobs/{uploaded['job_id']}")
                        if job["status"] == "failed":
                            raise RuntimeError(f"Ingestion failed: {job.get('error_code')}")
                        if job["status"] == "indexed":
                            break
                        if time.monotonic() > deadline:
                            raise RuntimeError("Ingestion timed out.")
                        await asyncio.sleep(0.25)
                summary["dataset_id"] = dataset_id
                summary["documents"] = mapping
                async with get_session_factory()() as session:
                    chunks = list((await session.scalars(select(DocumentChunkRecord).where(DocumentChunkRecord.namespace_id == UUID(dataset_id)))).all())
                chunks.sort(key=lambda c: (mapping[str(c.doc_id)], c.chunk_index))
                chunk_map = {c.chunk_id: mapping[str(c.doc_id)] for c in chunks}
                package = EvidencePackage([c.chunk_id for c in chunks], [c.chunk_id for c in chunks], [
                    EvidenceItem(f"E{i:03d}", c.chunk_id, c.tenant_id, c.namespace_id, c.doc_id, c.chunk_index,
                                 c.chunk_text, 1.0, ("provided_complete_corpus",)) for i, c in enumerate(chunks, 1)])
                texts_by_chunk = {c.chunk_id: c.chunk_text for c in chunks}
                summary["chunks"] = {c.chunk_id: {"source": chunk_map[c.chunk_id], "text": c.chunk_text} for c in chunks}
                (output / "results.json").write_text(json.dumps(summary, indent=2))
                print(f"Indexed {len(docs)} documents, {len(chunks)} real chunks.", flush=True)
                for model in MODELS:
                    os.environ["OPENAI_MODEL"] = model
                    get_settings.cache_clear()
                    for case in cases:
                        for path in ("complete_corpus_model", "app_pipeline"):
                            if guard.stop_reason:
                                raise RuntimeError(guard.stop_reason)
                            guard.label = f"{model}/{case['id']}/{path}"
                            start = time.monotonic()
                            first_call = len(guard.calls)
                            row = {"model": model, "case_id": case["id"], "group": case["group"], "path": path, "question": case["question"], "status": "completed"}
                            try:
                                if path == "complete_corpus_model":
                                    payload = {"model": model, "response_format": {"type": "json_object"}, "messages": [
                                        {"role": "system", "content": _build_system_prompt()},
                                        {"role": "user", "content": _build_user_prompt(query_text=case["question"], evidence_package=package)}]}
                                    request = urllib.request.Request(ENDPOINT, data=json.dumps(payload).encode(), headers={"Authorization": f"Bearer {key}", "Content-Type": "application/json"}, method="POST")
                                    def infer():
                                        with urllib.request.urlopen(request, timeout=90) as response:
                                            return json.loads(response.read())
                                    response = await asyncio.to_thread(infer)
                                    parsed = _parse_generation_payload(json.loads(response["choices"][0]["message"]["content"]))
                                    cited = set(parsed.cited_evidence_ids)
                                    quoted = parsed.citation_snippets
                                    quotes_ok = all(cid in texts_by_chunk and quoted.get(cid, "").strip() and " ".join(quoted[cid].split()).casefold() in " ".join(texts_by_chunk[cid].split()).casefold() for cid in cited)
                                    row.update(answer=parsed.answer_text, cited_chunks=sorted(cited), citation_snippets=quoted)
                                    row.update(score(case, parsed.answer_text, {chunk_map[c] for c in cited if c in chunk_map}, quotes_ok))
                                    draft = GroundedAnswerDraft(answer_text=parsed.answer_text, cited_evidence_ids=parsed.cited_evidence_ids,
                                        citation_snippets=parsed.citation_snippets, generator_provider="openrouter-live")
                                    row["app_validator_error_on_model_answer"] = _provider_validation_error(query_text=case["question"], evidence_package=package, draft=draft)
                                else:
                                    http_response, response = await checked(client, "POST", "/v1/query", json={"namespace_id": dataset_id, "query": case["question"], "requested_tier": "standard"})
                                    _, trace = await checked(client, "GET", f"/v1/runs/{http_response.headers['X-Trace-Id']}")
                                    row.update(response)
                                    row["trace"] = trace
                                    cited = {c["chunk_id"] for c in response["citations"]}
                                    quotes_ok = all(c["chunk_id"] in texts_by_chunk and " ".join(c["quote"].split()).casefold() in " ".join(texts_by_chunk[c["chunk_id"]].split()).casefold() for c in response["citations"])
                                    row.update(score(case, response["answer"], {chunk_map[c] for c in cited if c in chunk_map}, quotes_ok))
                                    async with get_session_factory()() as session:
                                        saved_trace = await session.get(QueryTrace, UUID(trace["run_id"]))
                                        evidence_debug = saved_trace.verifier_result.get("evidence_debug") or {}
                                    row["actual_evidence_debug"] = evidence_debug
                                    row["cited_sources"] = sorted({chunk_map[c] for c in cited if c in chunk_map})
                                    row["selected_sources"] = sorted({chunk_map[c] for c in evidence_debug.get("selected_evidence_ids", []) if c in chunk_map})
                                    row["required_sources_selected"] = set(case["sources"]) <= set(row["selected_sources"])
                            except Exception as exc:
                                row.update(status="error", error=f"{type(exc).__name__}: {str(exc).replace(key, '[REDACTED]')}", answer_correct=False, fully_supported=False)
                            row["elapsed_seconds"] = round(time.monotonic() - start, 3)
                            row["provider_attempts"] = len(guard.calls) - first_call
                            summary["results"].append(row)
                            summary["provider_attempts"] = guard.count
                            summary["stop_reason"] = guard.stop_reason
                            (output / "results.json").write_text(json.dumps(summary, indent=2))
                            print(f"{model} {case['id']} {path}: answer={row['answer_correct']} supported={row['fully_supported']} calls={row['provider_attempts']} seconds={row['elapsed_seconds']}", flush=True)
    finally:
        urllib.request.urlopen = saved_opener
        summary["provider_attempts"] = guard.count
        summary["stop_reason"] = guard.stop_reason
        (output / "results.json").write_text(json.dumps(summary, indent=2))


def main() -> None:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--run-free-models", action="store_true", help="Explicitly authorize the bounded live free-only test")
    parser.add_argument("--model", action="append", help="Pin one or more explicit :free model IDs instead of the defaults")
    parser.add_argument("--output", type=Path, default=HERE / "results" / time.strftime("%Y%m%d-%H%M%S"))
    args = parser.parse_args()
    if args.model:
        MODELS[:] = args.model
    if not args.run_free_models:
        parser.error("No requests sent. Pass --run-free-models to run the live evaluation.")
    key = os.environ.get("OPENROUTER_API_KEY") or dotenv_values(ROOT / ".env").get("OPENROUTER_API_KEY")
    if not key:
        parser.error("Configure OPENROUTER_API_KEY in the ignored project .env; never pass it as an argument.")
    if urlparse(ENDPOINT).hostname != "openrouter.ai":
        raise RuntimeError("Invalid OpenRouter destination.")
    args.output.mkdir(parents=True, exist_ok=False)
    asyncio.run(run(args.output, key))


if __name__ == "__main__":
    main()
