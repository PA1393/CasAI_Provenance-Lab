from types import SimpleNamespace
from unittest.mock import MagicMock

import pytest
from fastapi.testclient import TestClient
from postgrest.exceptions import APIError

from app.api.routes import rag as routes
from app.core.config import settings
from app.db import BackendSetupError
from app.main import app
from app.modules.rag import service
from app.modules.runs.issues import run_issue


def chunk(**changes):
    return {"chunk_id": "synthetic-1", "source_key": "synthetic-source",
            "chunk_text": "Synthetic fixture, not biological evidence.",
            "similarity": 0.7, "vault": "crop", **changes}


@pytest.fixture(autouse=True)
def offline(monkeypatch):
    monkeypatch.setattr(settings, "access_mode", "demo")
    monkeypatch.setattr(settings, "openai_api_key", "fixture-only")
    monkeypatch.setattr(service, "embed_query", lambda _: [0.1] * 1536)

    def unexpected(*args, **kwargs):
        raise AssertionError("Unexpected external client use")

    monkeypatch.setattr(service, "get_supabase", unexpected)
    monkeypatch.setattr(service, "OpenAI", unexpected)


def database(monkeypatch, data):
    fake = MagicMock()
    fake.rpc.return_value.execute.return_value = SimpleNamespace(data=data)
    monkeypatch.setattr(service, "get_supabase", lambda: fake)
    return fake


@pytest.mark.parametrize("endpoint", ["search", "ask"])
def test_missing_configuration_is_a_sanitized_503_not_empty_success(monkeypatch, endpoint):
    monkeypatch.setattr(settings, "openai_api_key", "")
    embedding = MagicMock(side_effect=AssertionError("Must not invoke embedding"))
    monkeypatch.setattr(service, "embed_query", embedding)
    response = TestClient(app).post(f"/api/v1/rag/{endpoint}", json={"query": "fixture"},
                                    headers={"Origin": settings.cors_origin})
    assert response.status_code == 503
    assert response.json() == {"detail": {"code": "vault_not_configured"}}
    assert response.headers["access-control-allow-origin"] == settings.cors_origin
    embedding.assert_not_called()


@pytest.mark.parametrize("code", ["PGRST202", "PGRST205", "42P01", "42883"])
def test_missing_schema_or_rpc_is_explained_without_provider_details(monkeypatch, code):
    fake = database(monkeypatch, [])
    fake.rpc.return_value.execute.side_effect = APIError({
        "code": code, "message": "synthetic-private-marker", "details": None, "hint": None,
    })
    response = TestClient(app).post("/api/v1/rag/search", json={"query": "fixture"})
    assert response.status_code == 503
    assert response.json() == {"detail": {"code": "vault_setup_required"}}
    assert "synthetic-private-marker" not in response.text
    assert "Coverage is unknown" in run_issue("extract", "vault_setup_required").message


@pytest.mark.parametrize("endpoint", ["search", "ask"])
def test_successful_no_matches_remains_success_and_never_generates(monkeypatch, endpoint):
    database(monkeypatch, [])
    generate = MagicMock(side_effect=AssertionError("No ungrounded model call"))
    monkeypatch.setattr(service, "generate_answer", generate)
    response = TestClient(app).post(f"/api/v1/rag/{endpoint}", json={"query": "fixture"})
    assert response.status_code == 200
    assert response.json() == ({"items": []} if endpoint == "search"
                               else {"answer": None, "sources": []})
    generate.assert_not_called()


@pytest.mark.parametrize("data", [
    None, {}, [{}], [chunk(similarity=float("nan"))], [chunk(similarity=1.1)],
    [chunk(vault="other")], [chunk(chunk_text=" ")], [chunk()] * 4,
])
def test_malformed_or_wrong_vault_evidence_cannot_be_returned_as_success(monkeypatch, data):
    database(monkeypatch, data)
    response = TestClient(app).post("/api/v1/rag/search", json={"query": "fixture"})
    assert response.status_code == 503
    assert response.json() == {"detail": {"code": "vault_unavailable"}}
    assert "Synthetic fixture" not in response.text


def test_public_answer_path_uses_strict_generation_with_validated_sources(monkeypatch):
    database(monkeypatch, [chunk()])
    generate = MagicMock(return_value="Fixture answer [1].")
    monkeypatch.setattr(service, "generate_answer", generate)
    response = TestClient(app).post("/api/v1/rag/ask", json={"query": "fixture"})
    assert response.status_code == 200
    assert response.json()["answer"] == "Fixture answer [1]."
    assert generate.call_args.kwargs == {"strict": True}
    assert generate.call_args.args[1][0]["vault"] == "crop"


@pytest.mark.parametrize("failure", ["initialization", "provider", "blank"])
def test_generation_failure_is_not_presented_as_no_matching_evidence(monkeypatch, failure):
    database(monkeypatch, [chunk()])
    fake = MagicMock()
    fake.chat.completions.create.return_value = SimpleNamespace(
        choices=[SimpleNamespace(message=SimpleNamespace(content="  "))],
    )
    if failure == "initialization":
        def factory(**kwargs):
            raise RuntimeError("synthetic-private-marker")
    else:
        def factory(**kwargs):
            return fake
        if failure == "provider":
            fake.chat.completions.create.side_effect = TimeoutError("synthetic-private-marker")
    monkeypatch.setattr(service, "OpenAI", factory)
    response = TestClient(app).post("/api/v1/rag/ask", json={"query": "fixture"})
    assert response.status_code == 503
    assert response.json() == {"detail": {"code": "answer_generation_unavailable"}}
    assert "synthetic-private-marker" not in response.text


def test_optional_legacy_generation_still_falls_back_without_logging_bodies(monkeypatch, caplog):
    def broken(**kwargs):
        raise RuntimeError("synthetic-private-marker")

    monkeypatch.setattr(service, "OpenAI", broken)
    assert service.generate_answer("fixture", [chunk()]) is None
    assert "synthetic-private-marker" not in caplog.text


def test_unknown_vault_error_codes_are_not_reflected(monkeypatch):
    def broken(**kwargs):
        raise service.VaultSearchError("synthetic-private-marker")

    monkeypatch.setattr(routes, "search_vault", broken)
    response = TestClient(app).post("/api/v1/rag/search", json={"query": "fixture"})
    assert response.status_code == 503
    assert response.json() == {"detail": {"code": "vault_unavailable"}}


def test_missing_database_config_does_not_spend_embedding_request(monkeypatch):
    def missing():
        raise BackendSetupError("synthetic-private-marker")

    monkeypatch.setattr(service, "get_supabase", missing)
    embed = MagicMock()
    monkeypatch.setattr(service, "embed_query", embed)
    response = TestClient(app).post("/api/v1/rag/ask", json={"query": "fixture"})
    assert response.status_code == 503
    assert response.json() == {"detail": {"code": "vault_not_configured"}}
    assert "synthetic-private-marker" not in response.text
    embed.assert_not_called()


@pytest.mark.parametrize("embedding", [
    [], [0.1] * 1535, [0.1] * 1537, [0.0] * 1536,
    [float("nan")] + [0.1] * 1535, [float("inf")] + [0.1] * 1535,
    [True] + [0.1] * 1535, ["0.1"] + [0.1] * 1535,
])
def test_malformed_embedding_never_reaches_rpc(monkeypatch, embedding):
    fake = database(monkeypatch, [])
    monkeypatch.setattr(service, "embed_query", lambda _: embedding)
    response = TestClient(app).post("/api/v1/rag/search", json={"query": "fixture"})
    assert response.status_code == 503
    assert response.json() == {"detail": {"code": "vault_unavailable"}}
    fake.rpc.assert_not_called()


@pytest.mark.parametrize("score", [0.2, 0.7])
def test_rpc_cannot_return_evidence_at_or_below_requested_threshold(monkeypatch, score):
    database(monkeypatch, [chunk(similarity=score)])
    generate = MagicMock()
    monkeypatch.setattr(service, "generate_answer", generate)
    response = TestClient(app).post("/api/v1/rag/ask", json={
        "query": "fixture", "match_threshold": 0.7,
    })
    assert response.status_code == 503
    assert response.json() == {"detail": {"code": "vault_unavailable"}}
    generate.assert_not_called()


@pytest.mark.parametrize("changes", [
    {"query": " "}, {"query": "x" * 4001}, {"match_count": -1},
    {"vaults": []}, {"vaults": ["../crop"]},
])
def test_direct_strict_call_has_same_bounds_before_external_work(monkeypatch, changes):
    fake = database(monkeypatch, [])
    embed = MagicMock()
    monkeypatch.setattr(service, "embed_query", embed)
    with pytest.raises(service.VaultSearchError, match="vault_unavailable"):
        service.search_vault(**({"query": "fixture", "strict": True} | changes))
    embed.assert_not_called()
    fake.rpc.assert_not_called()


def test_direct_strict_call_preserves_five_result_cap(monkeypatch):
    fake = database(monkeypatch, [])
    assert service.search_vault("fixture", match_count=999, strict=True) == []
    assert fake.rpc.call_args.args[1]["match_count"] == 5
