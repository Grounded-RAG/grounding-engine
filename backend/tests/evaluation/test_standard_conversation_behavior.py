"""Evaluation-style checks for conversational edge cases in Standard."""

from __future__ import annotations

import uuid
from dataclasses import dataclass

import pytest

from app.api.deps import TenantContext
from app.models import ExecutionTier
from app.schemas.query import QueryRequest
from app.services.query import execute_standard_query


@dataclass
class _FakeScalarResult:
    value: object | None

    def scalar_one_or_none(self):
        return self.value


class _FakeAsyncSession:
    def __init__(self, namespace: object | None) -> None:
        self.namespace = namespace
        self.added: list[object] = []

    async def execute(self, statement, params=None):
        del statement, params
        return _FakeScalarResult(self.namespace)

    def add(self, value) -> None:
        self.added.append(value)

    async def commit(self) -> None:
        return None

    async def rollback(self) -> None:
        return None

    async def refresh(self, value) -> None:
        return None


def _tenant_context() -> TenantContext:
    return TenantContext(
        tenant_id=uuid.uuid4(),
        tenant_name="tenant",
        subscription_plan="pro",  # type: ignore[arg-type]
        max_execution_tier=ExecutionTier.ENTERPRISE,
        api_key_id=uuid.uuid4(),
        api_key_label="test-key",
    )


@pytest.mark.asyncio()
@pytest.mark.parametrize(
    "query_text",
    [
        "hi",
        "hello!",
        "thanks",
        "what can you do",
        "hi how are you",
        "hello can you help me",
    ],
)
async def test_standard_conversation_uses_the_same_pipeline(
    monkeypatch, query_text: str
) -> None:
    """Conversational filler should stay friendly without pretending to be grounded."""

    namespace = type(
        "NamespaceStub",
        (),
        {"min_execution_tier": ExecutionTier.STANDARD},
    )()
    session = _FakeAsyncSession(namespace)

    from unittest.mock import AsyncMock
    from app.pipeline.contracts import GroundedAnswerDraft
    from app.services.retrieval import RetrievalBundle

    retrieve = AsyncMock(return_value=RetrievalBundle([], [], []))
    generate = AsyncMock(
        return_value=GroundedAnswerDraft(
            "I can help explore the connected sources.",
            [],
            {},
            "fixture",
            is_refusal=True,
        )
    )
    monkeypatch.setattr("app.services.query.retrieve_hybrid_candidates", retrieve)
    monkeypatch.setattr("app.services.query.generate_answer_from_evidence", generate)
    result = await execute_standard_query(
        session=session,
        tenant_context=_tenant_context(),
        query_request=QueryRequest(namespace_id=uuid.uuid4(), query=query_text),
    )

    assert result.response.verification_status == "degraded"
    assert result.response.degraded_reasons == ["NO_GROUNDED_EVIDENCE"]
    retrieve.assert_awaited_once()
    generate.assert_awaited_once()
    assert result.response.answer == generate.return_value.answer_text
