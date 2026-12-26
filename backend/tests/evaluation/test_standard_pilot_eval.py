"""Keep the pilot's semantic cases as eval inputs, without a local answer oracle."""

import json
from scripts.run_standard_pilot_eval import QUESTIONS, build_pilot_evidence_package
from app.core.grounded_prompt import build_user_prompt


def test_pilot_questions_and_source_facts_are_preserved_for_model_evaluation():
    package = build_pilot_evidence_package()
    assert len(QUESTIONS) == 18
    for question in QUESTIONS:
        payload = json.loads(
            build_user_prompt(query_text=question.query, evidence_package=package)
        )
        assert payload["question"] == question.query
        assert question.expected_answer
        assert len(payload["evidence"]) == len(package.items)
        assert "query_kind" not in payload
