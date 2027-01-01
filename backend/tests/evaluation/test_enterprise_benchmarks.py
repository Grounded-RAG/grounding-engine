"""Benchmark-style evaluation coverage for Enterprise retrieval upgrades."""

from __future__ import annotations

import uuid

from app.core.query_analysis import (
    build_query_plan,
    refine_query_plan_for_execution_tier,
)
from app.models import ExecutionTier
from app.pipeline.contracts import FusedRetrievedChunk
from app.services.evidence import package_evidence
from app.services.retrieval import RetrievalBundle


def _comparison_bundle() -> RetrievalBundle:
    tenant_id = uuid.uuid4()
    namespace_id = uuid.uuid4()
    option_a_doc = uuid.uuid4()
    option_b_doc = uuid.uuid4()
    return RetrievalBundle(
        sparse_hits=[],
        dense_hits=[],
        fused_hits=[
            FusedRetrievedChunk(
                chunk_id="option-a-cost",
                tenant_id=tenant_id,
                namespace_id=namespace_id,
                document_id=option_a_doc,
                chunk_index=0,
                text="Option A costs $400 per month and needs two engineers.",
                fused_score=0.96,
                sources=("dense", "sparse"),
                section_title="Option A",
                section_slug="option-a",
                chunk_role="section_body",
            ),
            FusedRetrievedChunk(
                chunk_id="option-a-uptime",
                tenant_id=tenant_id,
                namespace_id=namespace_id,
                document_id=option_a_doc,
                chunk_index=1,
                text="Option A provides 99.9% uptime coverage.",
                fused_score=0.9,
                sources=("dense",),
                section_title="Option A",
                section_slug="option-a",
                chunk_role="section_list",
                is_list_block=True,
            ),
            FusedRetrievedChunk(
                chunk_id="option-b-cost",
                tenant_id=tenant_id,
                namespace_id=namespace_id,
                document_id=option_b_doc,
                chunk_index=0,
                text="Option B costs $520 per month and needs one engineer.",
                fused_score=0.88,
                sources=("sparse",),
                section_title="Option B",
                section_slug="option-b",
                chunk_role="section_body",
            ),
        ],
    )


def _multi_part_bundle() -> RetrievalBundle:
    tenant_id = uuid.uuid4()
    namespace_id = uuid.uuid4()
    document_id = uuid.uuid4()
    return RetrievalBundle(
        sparse_hits=[],
        dense_hits=[],
        fused_hits=[
            FusedRetrievedChunk(
                chunk_id="pilot-start",
                tenant_id=tenant_id,
                namespace_id=namespace_id,
                document_id=document_id,
                chunk_index=0,
                text="The pilot started in March 2025.",
                fused_score=0.95,
                sources=("dense", "sparse"),
                section_title="Pilot Overview",
                section_slug="pilot-overview",
                chunk_role="section_body",
            ),
            FusedRetrievedChunk(
                chunk_id="charger-installation",
                tenant_id=tenant_id,
                namespace_id=namespace_id,
                document_id=document_id,
                chunk_index=1,
                text="The charging stations were installed in April 2025.",
                fused_score=0.92,
                sources=("dense",),
                section_title="Charging Infrastructure",
                section_slug="charging-infrastructure",
                chunk_role="section_body",
            ),
            FusedRetrievedChunk(
                chunk_id="pilot-end",
                tenant_id=tenant_id,
                namespace_id=namespace_id,
                document_id=document_id,
                chunk_index=2,
                text="The pilot ended in July 2025.",
                fused_score=0.89,
                sources=("sparse",),
                section_title="Pilot Overview",
                section_slug="pilot-overview",
                chunk_role="section_body",
            ),
        ],
    )


def test_execution_tiers_do_not_change_question_planning_or_override_evidence_budgets() -> (
    None
):
    """Enterprise should improve controlled planning and evidence coverage on hard queries."""

    comparison_query = "Compare option A and option B deployment costs and staffing."
    standard_comparison_plan = build_query_plan(comparison_query)
    enterprise_comparison_plan = refine_query_plan_for_execution_tier(
        standard_comparison_plan,
        execution_tier=ExecutionTier.ENTERPRISE,
    )

    comparison_bundle = _comparison_bundle()
    standard_comparison_package = package_evidence(
        comparison_bundle,
        query_text=comparison_query,
        limit=2,
        execution_tier=ExecutionTier.STANDARD,
    )
    enterprise_comparison_package = package_evidence(
        comparison_bundle,
        query_text=comparison_query,
        limit=2,
        execution_tier=ExecutionTier.ENTERPRISE,
    )

    multi_part_query = "When did the pilot start, when were the charging stations installed, and when did the pilot end?"
    multi_part_bundle = _multi_part_bundle()
    standard_multi_part_package = package_evidence(
        multi_part_bundle,
        query_text=multi_part_query,
        limit=1,
        execution_tier=ExecutionTier.STANDARD,
    )
    enterprise_multi_part_package = package_evidence(
        multi_part_bundle,
        query_text=multi_part_query,
        limit=1,
        execution_tier=ExecutionTier.ENTERPRISE,
    )

    standard_score = 0
    enterprise_score = 0

    standard_score += len(standard_comparison_plan.retrieval_queries)
    enterprise_score += len(enterprise_comparison_plan.retrieval_queries)

    standard_score += len(
        {item.document_id for item in standard_comparison_package.items}
    )
    enterprise_score += len(
        {item.document_id for item in enterprise_comparison_package.items}
    )

    standard_score += len(standard_multi_part_package.items)
    enterprise_score += len(enterprise_multi_part_package.items)

    assert enterprise_score == standard_score
    assert (
        enterprise_comparison_plan.retrieval_queries
        == standard_comparison_plan.retrieval_queries
    )
    assert len(enterprise_comparison_package.items) == 2
    assert len(enterprise_multi_part_package.items) == 1
