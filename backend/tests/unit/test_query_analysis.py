"""Generic context planning, rather than question-type classification."""

import pytest
from app.core.query_analysis import (
    build_query_plan,
    build_query_profile,
    build_conversation_context,
    refine_query_plan_for_execution_tier,
    tokenize_meaningful_terms,
)
from app.models import ExecutionTier


@pytest.mark.parametrize(
    "question",
    [
        "Hi",
        "What is this about?",
        "When was it finished?",
        "What are her roles?",
        "How many?",
        "Is that true?",
        "ይህ ስለ ምን ነው?",
    ],
)
def test_question_is_preserved_without_classification_or_spell_rewrites(question):
    plan = build_query_plan(question)
    assert plan.raw_query_text == plan.resolved_query_text == question
    assert plan.retrieval_queries == (question,)
    assert plan.profile.query_kind == "open"
    assert not plan.profile.semantic_tags
    assert not plan.profile.attribute_terms
    assert (
        refine_query_plan_for_execution_tier(
            plan, execution_tier=ExecutionTier.ENTERPRISE
        )
        is plan
    )


def test_context_is_bounded_ordered_and_never_treated_as_source_facts():
    messages = [{"role": "user", "content": f"question {i}"} for i in range(12)]
    messages += [{"role": "assistant", "content": "An unverified earlier answer."}]
    context = build_conversation_context(messages=messages)
    plan = build_query_plan("Tell me more.", conversation_context=context)
    assert len(plan.conversation_messages) == 8
    assert plan.conversation_messages[-1]["role"] == "assistant"
    assert "An unverified earlier answer." not in " ".join(plan.retrieval_queries)
    assert plan.resolved_query_text == "Tell me more."
    assert len(plan.retrieval_queries) <= 2


def test_tokens_are_unicode_without_domain_synonyms():
    assert "ሰነድ" in tokenize_meaningful_terms("ይህ ሰነድ")
    profile = build_query_profile("work experiance")
    assert profile.terms == profile.expanded_terms == {"work", "experiance"}
