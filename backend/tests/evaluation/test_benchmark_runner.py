"""Tests for the benchmark runner foundation."""

from __future__ import annotations

import pytest

from tests.evaluation.benchmark_runner import load_cases_for_suites, run_benchmark
from tests.evaluation.benchmark_report import build_summary, render_markdown_report
from tests.evaluation.benchmark_schema import (
    BenchmarkBehavior, BenchmarkCase, BenchmarkPerformance, BenchmarkResult,
)


def test_report_exposes_failures_degradation_and_stage_times() -> None:
    results = [
        BenchmarkResult(
            run_id="test", variant="standard_hybrid", query_id="1", query="test", answer="",
            error="provider unavailable",
        ),
        BenchmarkResult(
            run_id="test", variant="standard_hybrid", query_id="2", query="test", answer="partial",
            behavior=BenchmarkBehavior(degraded=True, degraded_reasons=["PARTIAL_SUPPORT"]),
            performance=BenchmarkPerformance(retrieval_ms=100, answering_ms=200, total_latency_ms=300),
        ),
    ]
    summary = build_summary(results)
    variant = summary["variants"]["standard_hybrid"]
    assert variant["error_count"] == 1
    assert variant["degraded_count"] == 1
    assert variant["degraded_reasons"] == {"PARTIAL_SUPPORT": 1}
    assert variant["mean_stage_latencies_ms"]["retrieval_ms"] == 50
    assert variant["main_failure"] == "execution_error"
    report = render_markdown_report(summary, results)
    assert "fixture" in report.lower()
    assert "PARTIAL_SUPPORT" in report
    assert "provider unavailable" in report


@pytest.mark.asyncio()
async def test_local_pipeline_benchmark_does_not_read_expected_answer() -> None:
    """Diagnostic answers must come from production code, never the answer key."""

    case = BenchmarkCase(
        id="local", query="Which company supplied the vans?",
        query_type="lookup", difficulty="easy",
        expected_answer="INJECTED ANSWER KEY",
        candidate_chunks=[{
            "chunk_id": "fleet", "text": "The city purchased 9 electric vans from Heliox Transit.",
        }],
        ground_truth_chunk_ids=["fleet"],
    )
    results = await run_benchmark(cases=[case], variant_names=["standard_local_pipeline"])
    assert results[0].error is None
    assert "Heliox Transit" in results[0].answer
    assert "INJECTED" not in results[0].answer
    assert results[0].execution_mode == "local_pipeline"


@pytest.mark.asyncio
async def test_fixture_benchmark_runs_temporal_variants() -> None:
    cases = load_cases_for_suites(["temporal_freshness"])

    results = await run_benchmark(
        cases=cases,
        variant_names=["enterprise_temporal_rag", "enterprise_temporal_no_freshness"],
        run_id="test-run",
    )

    assert results
    assert {result.variant for result in results} == {
        "enterprise_temporal_rag",
        "enterprise_temporal_no_freshness",
    }
    temporal = [result for result in results if result.variant == "enterprise_temporal_rag"]
    non_temporal = [
        result for result in results if result.variant == "enterprise_temporal_no_freshness"
    ]
    assert sum(result.metrics.temporal_accuracy for result in temporal) > sum(
        result.metrics.temporal_accuracy for result in non_temporal
    )


@pytest.mark.asyncio
async def test_fixture_benchmark_records_unknown_variant_error() -> None:
    cases = load_cases_for_suites(["temporal_freshness"])

    with pytest.raises(ValueError, match="Unknown benchmark variants"):
        await run_benchmark(cases=cases, variant_names=["missing_variant"])
