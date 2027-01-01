"""Checks for the scoring code, so a wrong metric cannot flatter a system."""

import pytest

from run import reciprocal_rank_fusion, score_ranking


def test_perfect_ranking_scores_one():
    assert score_ranking(["a", "b"], {"a": 2, "b": 1}) == {"ndcg": 1.0, "recall": 1.0, "hit": 1.0}


def test_irrelevant_ranking_scores_zero():
    assert score_ranking(["x", "y"], {"a": 1}) == {"ndcg": 0.0, "recall": 0.0, "hit": 0.0}


def test_lower_rank_scores_less():
    assert score_ranking(["x", "a"], {"a": 1})["ndcg"] == pytest.approx(0.6309, abs=1e-4)


def test_repeated_chunks_of_one_document_count_once():
    assert score_ranking(["a", "a", "a"], {"a": 1, "b": 1})["recall"] == 0.5


def test_fusion_prefers_items_found_by_both_searches():
    assert reciprocal_rank_fusion(["a", "b"], ["c", "b"])[0] == "b"
