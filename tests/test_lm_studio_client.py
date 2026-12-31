from unittest.mock import MagicMock

from services import lm_studio_client


def test_lm_studio_is_opt_in_and_never_sends_evidence_to_remote_host(monkeypatch):
    session = MagicMock()
    monkeypatch.setattr(lm_studio_client.requests, "Session", session)
    monkeypatch.delenv("EDGEIQ_LOCAL_LLM", raising=False)
    monkeypatch.setenv("LM_STUDIO_MODEL", "test-model")
    assert lm_studio_client.lm_studio_structured([], {}, role="analyst", timeout=10) is None
    monkeypatch.setenv("EDGEIQ_LOCAL_LLM", "lmstudio")
    monkeypatch.setenv("LM_STUDIO_BASE_URL", "http://example.com/v1")
    assert lm_studio_client.lm_studio_structured([], {}, role="analyst", timeout=10) is None
    session.assert_not_called()


def test_lm_studio_requests_json_schema_and_rejects_redirects(monkeypatch):
    monkeypatch.setenv("EDGEIQ_LOCAL_LLM", "lmstudio")
    monkeypatch.setenv("LM_STUDIO_BASE_URL", "http://127.0.0.1:1234/v1")
    monkeypatch.setenv("LM_STUDIO_ANALYST_MODEL", "local-model")
    session = MagicMock()
    monkeypatch.setattr(lm_studio_client.requests, "Session", lambda: session)
    client = session.__enter__.return_value
    response = client.post.return_value
    response.status_code = 200
    response.json.return_value = {"choices": [{"message": {"content": '{"answer":"grounded"}'}}]}
    schema = {"type": "object"}
    assert lm_studio_client.lm_studio_structured([], schema, role="analyst", timeout=60) == {"answer": "grounded"}
    kwargs = client.post.call_args.kwargs
    assert kwargs["allow_redirects"] is False
    assert kwargs["timeout"] == (1, 12)
    assert kwargs["json"]["response_format"]["json_schema"]["schema"] == schema
    response.status_code = 302
    assert lm_studio_client.lm_studio_structured([], schema, role="analyst", timeout=10) is None
