"""Bounded query and conversation context, without question classification."""

from __future__ import annotations
import re
from dataclasses import dataclass
from typing import Any, Mapping, Sequence

from app.core.grounded_prompt import bounded_conversation
from app.models import ExecutionTier


@dataclass(frozen=True)
class QueryProfile:
    raw_text: str
    normalized_text: str
    terms: frozenset[str]
    expanded_terms: frozenset[str]
    # Retain neutral legacy trace fields for API compatibility, never dispatch.
    attribute_terms: frozenset[str] = frozenset()
    context_terms: frozenset[str] = frozenset()
    semantic_tags: frozenset[str] = frozenset()
    query_kind: str = "open"
    document_reference_rank: int | None = None


@dataclass(frozen=True)
class ConversationContext:
    recent_user_queries: tuple[str, ...] = ()
    recent_assistant_messages: tuple[str, ...] = ()
    messages: tuple[dict[str, str], ...] = ()


@dataclass(frozen=True)
class QueryPlan:
    raw_query_text: str
    resolved_query_text: str
    profile: QueryProfile
    retrieval_query_text: str
    retrieval_queries: tuple[str, ...]
    explanation: str
    used_conversation_context: bool
    conversation_messages: tuple[dict[str, str], ...] = ()


def tokenize_meaningful_terms(text: str) -> set[str]:
    """Unicode tokens; no semantic synonyms, question vocabulary or spell rules."""
    return set(re.findall(r"\w+", text.casefold(), flags=re.UNICODE))


def build_query_profile(query_text: str) -> QueryProfile:
    terms = frozenset(tokenize_meaningful_terms(query_text))
    return QueryProfile(
        query_text, " ".join(query_text.casefold().split()), terms, terms
    )


def build_conversation_context(
    *,
    recent_user_queries: Sequence[str] = (),
    recent_assistant_messages: Sequence[str] = (),
    messages: Sequence[Mapping[str, str]] = (),
) -> ConversationContext:
    history = bounded_conversation(
        messages or tuple({"role": "user", "content": q} for q in recent_user_queries)
    )
    return ConversationContext(
        tuple(recent_user_queries[-4:]), tuple(recent_assistant_messages[-2:]), history
    )


def build_query_plan(
    query_text: str, *, conversation_context: ConversationContext | None = None
) -> QueryPlan:
    current = query_text.strip()
    history = conversation_context.messages if conversation_context else ()
    # Apply the same bounded context search to every turn. Assistant replies are
    # not injected into retrieval as asserted facts, and never become evidence.
    previous = [m["content"] for m in history if m["role"] == "user"][-2:]
    context = "\n".join([*previous, current])[-8000:]
    queries = tuple(dict.fromkeys(q for q in (current, context) if q))
    return QueryPlan(
        current,
        current,
        build_query_profile(current),
        current,
        queries,
        "Search the current question and bounded prior user context.",
        bool(history),
        history,
    )


def refine_query_plan_for_execution_tier(
    plan: QueryPlan, *, execution_tier: ExecutionTier
) -> QueryPlan:
    return plan


def final_answer_mode(profile: QueryProfile) -> str:
    """Neutral legacy trace label; no answer-mode selection exists."""
    return "open"


def query_plan_metadata(plan: QueryPlan) -> dict[str, Any]:
    return {
        "raw_query_text": plan.raw_query_text,
        "resolved_query_text": plan.resolved_query_text,
        "query_kind": "open",
        "attribute_terms": [],
        "context_terms": [],
        "semantic_tags": [],
        "document_reference_rank": None,
        "retrieval_query_text": plan.retrieval_query_text,
        "retrieval_queries": list(plan.retrieval_queries),
        "explanation": plan.explanation,
        "used_conversation_context": plan.used_conversation_context,
    }
