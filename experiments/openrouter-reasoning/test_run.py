"""Offline safety and scoring regressions; these never contact a model provider."""
import importlib.util
import io
import json
import urllib.request
from pathlib import Path

import pytest

spec = importlib.util.spec_from_file_location("free_reasoning_run", Path(__file__).with_name("run.py"))
module = importlib.util.module_from_spec(spec)
spec.loader.exec_module(module)


def request(model="test/model:free", **extra):
    return urllib.request.Request(module.ENDPOINT, data=json.dumps({"model": model, **extra}).encode(), method="POST")


def test_refuses_paid_models_fallbacks_and_plugins_without_network(tmp_path):
    def forbidden(*args, **kwargs):
        raise AssertionError("Unexpected network call")
    guard = module.FreeOnlyTransport(forbidden, tmp_path / "calls.jsonl", ["test/model:free"])
    for candidate in (request("test/model"), request(models=["paid/model"]), request(plugins=[])):
        with pytest.raises(RuntimeError, match="Refused"):
            guard(candidate)
    assert guard.count == 0


def test_enforces_zero_price_token_cap_and_attempt_budget(tmp_path):
    captured = []
    body = json.dumps({"usage": {"cost": 0}, "model": "test/model"}).encode()
    def opener(req, timeout):
        captured.append((json.loads(req.data), timeout))
        return io.BytesIO(body)
    guard = module.FreeOnlyTransport(opener, tmp_path / "calls.jsonl", ["test/model:free"], limit=1)
    with guard(request(provider={"max_price": {"prompt": 999}}, max_tokens=99999), timeout=500) as response:
        assert response.read() == body
    assert captured[0][0]["provider"] == {"max_price": {"prompt": 0, "completion": 0, "request": 0}, "allow_fallbacks": False}
    assert captured[0][0]["max_tokens"] == 1536
    assert captured[0][1] == 90
    with pytest.raises(RuntimeError, match="budget"):
        guard(request())
    assert len(captured) == 1


@pytest.mark.parametrize("usage", [{}, {"cost": "0.01"}])
def test_missing_or_nonzero_cost_stops_further_requests(tmp_path, usage):
    guard = module.FreeOnlyTransport(lambda *args, **kwargs: io.BytesIO(json.dumps({"usage": usage}).encode()), tmp_path / "calls.jsonl", ["test/model:free"])
    with pytest.raises(RuntimeError, match="cost"):
        guard(request())
    with pytest.raises(RuntimeError, match="cost"):
        guard(request())
    assert guard.count == 1


def test_correct_answer_does_not_pass_with_missing_bridge_source():
    case = {"answer_pattern": "Asterfield", "sources": ["charter", "register"]}
    result = module.score(case, "Asterfield", {"register"}, True)
    assert result["answer_correct"] is True
    assert result["fully_supported"] is False
    assert module.score(case, "Asterfield", {"charter", "register"}, True)["fully_supported"]
    assert not module.score(case, "Asterfield", {"charter", "register"}, False)["fully_supported"]


def test_abstention_does_not_pass_if_it_invents_a_precise_date():
    case = {"answer_pattern": "not provided", "sources": [], "forbid_pattern": "2024-03-01"}
    assert not module.score(case, "Not provided, probably 2024-03-01", set(), True)["answer_correct"]


def test_rate_limit_detail_is_recorded_without_credentials(tmp_path):
    import urllib.error
    def fail(req, timeout):
        raise urllib.error.HTTPError(module.ENDPOINT, 429, "rate limited", {}, io.BytesIO(b'{"error":{"message":"upstream test-secret"}}'))
    guard = module.FreeOnlyTransport(fail, tmp_path / "calls.jsonl", ["test/model:free"])
    req = request()
    req.add_header("Authorization", "Bearer test-secret")
    with pytest.raises(RuntimeError, match="429"):
        guard(req)
    assert "test-secret" not in (tmp_path / "calls.jsonl").read_text()
    assert "upstream" in guard.calls[0]["error_detail"]


def test_temporary_shared_pool_limit_gets_only_one_bounded_retry(tmp_path, monkeypatch):
    import urllib.error
    monkeypatch.setattr(module.time, "sleep", lambda _: None)
    calls = []
    def opener(req, timeout):
        calls.append(1)
        raise urllib.error.HTTPError(module.ENDPOINT, 429, "upstream", {}, io.BytesIO(b'{"error":{"metadata":{"limit_source":"upstream_provider_shared_pool"}}}'))
    guard = module.FreeOnlyTransport(opener, tmp_path / "calls.jsonl", ["test/model:free"])
    with pytest.raises(module.SharedPoolRateLimit):
        guard(request())
    assert len(calls) == 2 and guard.count == 2
    assert guard.stop_reason is None
