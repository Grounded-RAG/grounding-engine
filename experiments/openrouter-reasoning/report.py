"""Enrich saved results from local traces and write a report; no model calls."""
from __future__ import annotations

import json
import statistics
from pathlib import Path

import psycopg

HERE = Path(__file__).resolve().parent


def main() -> None:
    cases = {c["id"]: c for c in json.loads((HERE / "cases.json").read_text())}
    # Public run.selected_evidence_ids currently contains final cited IDs, not the
    # complete input evidence package. Use the saved evidence_debug for attribution.
    with psycopg.connect("postgresql://grounded:grounded@localhost:5433/grounded") as connection:
        for path in sorted((HERE / "results").glob("*/results.json")):
            result = json.loads(path.read_text())
            chunk_sources = {cid: data["source"] for cid, data in result.get("chunks", {}).items()}
            for row in result["results"]:
                if row["path"] != "app_pipeline" or "trace" not in row:
                    continue
                trace = connection.execute("SELECT verifier_result FROM query_traces WHERE trace_id=%s", (row["trace"]["run_id"],)).fetchone()
                debug = (trace[0].get("evidence_debug") or {}) if trace else {}
                row["actual_evidence_debug"] = debug
                row["cited_sources"] = sorted({chunk_sources[c["chunk_id"]] for c in row.get("citations", []) if c["chunk_id"] in chunk_sources})
                row["selected_sources"] = sorted({chunk_sources[cid] for cid in debug.get("selected_evidence_ids", []) if cid in chunk_sources})
                row["required_sources_selected"] = set(cases[row["case_id"]]["sources"]) <= set(row["selected_sources"])
            path.write_text(json.dumps(result, indent=2) + "\n")
    result = json.loads((HERE / "results/nemotron/results.json").read_text())
    calls = [json.loads(line) for path in (HERE / "results").rglob("*.jsonl") for line in path.read_text().splitlines()]
    completed = [r for r in result["results"] if r.get("status") == "completed"]
    raw = [r for r in completed if r["path"] == "complete_corpus_model"]
    app = [r for r in completed if r["path"] == "app_pipeline"]
    by_id = {(r["case_id"], r["path"]): r for r in completed}
    lines = [
        "# Free OpenRouter reasoning check — 2026-11-18", "",
        "User-selected model: `nvidia/nemotron-3-ultra-550b-a55b:free`, through the real",
        "`openai_compatible_v1` app generation path. Requests ran on OpenRouter providers,",
        "not this computer. Both locally loaded neural models were unloaded.", "",
        "Eight authored, fictional business records were uploaded through the app API and",
        "indexed by the actual Docker ingestion worker into PostgreSQL/Qdrant/MinIO. All",
        "model prompts and responses are saved in results/*/provider_calls.jsonl without",
        "authorization headers. Document hashes, full source chunks, traces, timings, and",
        "fixed scoring criteria are in cases.json and results/nemotron/results.json.", "",
        "## Observed results", "",
        "These are answer-content results on a small hand-authored pack, not a benchmark",
        "estimate. The full-corpus path bypasses app retrieval, date rules, and validation.",
        "The app path uses real API routes in-process through ASGI transport, real local",
        "services, existing local hash embeddings, generation, validation, and saved traces.",
        "The UI's Docker profile remains the earlier deterministic configuration; it was",
        "not switched to cloud inference. No UI live-model result is claimed.", "",
        "| Completed capability cases | Full-corpus model: answer correct | App: final answer correct |",
        "| --- | --- | --- |",
    ]
    for group, label in (("date", "Date reasoning"), ("multi_hop", "Multi-hop")):
        a = [r for r in raw if r["group"] == group]
        b = [r for r in app if r["group"] == group]
        lines.append(f"| {label} | {sum(r['answer_correct'] for r in a)}/{len(a)} | {sum(r['answer_correct'] for r in b)}/{len(b)} |")
    lines += [f"| Total completed | {sum(r['answer_correct'] for r in raw)}/{len(raw)} | {sum(r['answer_correct'] for r in app)}/{len(app)} |", "",
        f"Only **{sum(r['fully_supported'] for r in raw)}/{len(raw)}** full-corpus responses also met the strict citation-ID, complete",
        "source-chain, and literal-quote contract. Correct answer content alone does not",
        "establish a valid grounded response. The two successful app answers both passed",
        "those support checks. Source-chain selection below comes from the saved internal",
        "evidence_debug, because the public run selected_evidence_ids field currently",
        "records final citation IDs rather than the complete selected package.", "",
        "| Case | Expected answer | Full-corpus answer | App final answer | Required source chain selected? |",
        "| --- | --- | --- | --- | --- |",
    ]
    expected = {"date_leap": "29 February 2024", "date_year_boundary": "30 December 2024", "date_calendar_arithmetic": "20 May 2024", "date_superseded": "20 May 2024", "hop_two_employer": "Asterfield Engineering", "hop_three_escalation": "seabrook-escalation@asterfield.example"}
    for case_id, answer in expected.items():
        a = by_id.get((case_id, "complete_corpus_model"), {})
        b = by_id.get((case_id, "app_pipeline"), {})
        lines.append(f"| {case_id} | {answer} | {a.get('answer', 'Not completed')} | {b.get('answer', 'Not completed')} | {b.get('required_sources_selected')} |")
    lines += ["", "## Blocking causes, separated from model reasoning", "",
        "1. **Flattened source headers break relative-date anchoring.** The selected Harbor",
        "   chunk starts with its heading and `Session date: 2024-03-01` on the same line.",
        "   The helper requires the label at line start, so it rejects the anchor before",
        "   any provider call. An offline replay of the actual stored chunk raised",
        "   `TemporalReasoningError: The relative event date requires a valid session date anchor.`",
        "   The original, unflattened source resolves correctly. Fix source boundary",
        "   preservation or anchored-label parsing; do not invent an anchor.", "",
        "2. **Correct dates come with nonliteral citation snippets.** The Lumen response",
        "   joined `Session date: 2025-01-01` to the event sentence using an ellipsis.",
        "   The cabinet response joined sentences while omitting intervening receipt",
        "   details. Those are not contiguous literal source excerpts. The app correctly",
        "   rejects them, but repeats the request and receives the same invalid snippets.",
        "   Require verbatim contiguous spans, or validate multiple excerpts explicitly;",
        "   weakening quote validation would hide the problem.", "",
        "3. **The two-hop evidence bridge is dropped.** For the employer question, the",
        "   package contains the charter, receipt, and change notice, excluding the",
        "   personnel register needed to connect Elena Varga to Asterfield Engineering.",
        "   Nemotron acknowledges that its supplied package lacks the employer fact.",
        "   The three-hop question selects charter + personnel + supplier directory and",
        "   succeeds. Evidence selection, not a missing fact in the model, explains the",
        "   difference in these two observed queries.", "",
        "4. **Citation label/chunk-ID protocol mismatch.** Some correct model responses",
        "   cite labels such as E003 instead of the requested full chunk ID. The adapter",
        "   rejects unknown chunk IDs. Use one consistent protocol or resolve only exact",
        "   supplied-label aliases; never accept an invented source.", "",
        "## Latency and cost", "",
        f"- Full-corpus answer latency median: **{statistics.median(r['elapsed_seconds'] for r in raw):.2f} s** across six completed calls.",
        f"- App final-response latency median: **{statistics.median(r['elapsed_seconds'] for r in app):.2f} s** across six cases, including one pre-model rejection.",
        "- The failed two-hop app case took about 60 seconds and made two generation calls.",
        "  Repeated validation attempts contribute materially to time and free-quota use.",
        f"- Across all setup/availability/capability stages: **{len(calls)} provider HTTP attempts**,",
        f"  **{sum('response' in c for c in calls)} successful responses**, **{sum('http_status' in c for c in calls)} HTTP failures**.",
        "- Every successful response reported `usage.cost = 0`. Each request pinned a",
        "  :free model, disallowed fallback routing, and enforced zero maximum prompt,",
        "  completion, and per-request prices. No credits were purchased or paid call made.", "",
        "## Rate limits and incomplete checks", "",
        "Gemma's first request returned 429. ERNIE answered one date case correctly,",
        "then hit its provider's shared token-pool limit. LFM used its 1536-token budget",
        "on reasoning without returning answer content, then hit its provider's shared",
        "rate limit. These failures remain recorded and are not silently discarded.", "",
        "After Nemotron completed the six date/multi-hop cases, the direct-lookup request",
        "returned `openrouter_free_tier_daily`: limit 50, remaining 0. The run stopped",
        "without purchasing credits or switching to a paid model. The direct-lookup and",
        "two abstention controls were therefore not completed. Account dollar usage is",
        "not a free-request counter; the earlier usage_daily=0 does not prove no prior",
        "free requests. This run's own audited attempt count is stated above.", "",
        "## Verification and limits", "",
        "- Offline safety/scoring tests: 8 passed; no inference in these tests.",
        "- Ruff on the experiment code: passed. Git whitespace checks: passed.",
        "- Application production code was not changed in this evaluation stage. Earlier",
        "  backend/frontend test results are not claimed as rerun here.",
        "- No LoCoMo, local document-QA inference, paid embeddings, or paid generation.",
        "- Local hash retrieval remains a limitation; this does not measure neural",
        "  retrieval quality, real customer-document performance, or robust general",
        "  reasoning accuracy. Prompts, output cap, and free-provider availability also",
        "  limit the result. No pass-rate claims are made for the uncompleted controls.", "",
        "Review: checked free-only routing and failure stops, bounded retries, source",
        "provenance, quote scoring, partial-result preservation, and credential redaction.",
        "Next implementation priorities are the source date boundary, citation contract,",
        "and evidence-bridge selection. Keep the original failed cases as regressions.",
    ]
    (HERE / "report.md").write_text("\n".join(lines) + "\n")


if __name__ == "__main__":
    main()
