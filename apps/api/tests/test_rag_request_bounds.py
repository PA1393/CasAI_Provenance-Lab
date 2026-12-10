"""Request constraints run before retrieval/model work; no live providers used."""

import pytest
from fastapi.testclient import TestClient
from pydantic import ValidationError

from app.api.routes import rag
from app.core.config import settings
from app.main import app
from app.schemas.rag import RagAskRequest, RagSearchRequest

INVALID = [
    {"query": ""}, {"query": " \n\t "}, {"query": "x" * 4001},
    {"match_count": 0}, {"match_count": -1}, {"match_count": True},
    {"match_count": 1.5}, {"match_count": "3"},
    {"vaults": []}, {"vaults": ["crop"] * 6}, {"vaults": [""]},
    {"vaults": [" "]}, {"vaults": ["../crop"]},
    {"vaults": ["x" * 65]}, {"vaults": ["crop?private=yes"]},
]


@pytest.mark.parametrize("model", [RagSearchRequest, RagAskRequest])
@pytest.mark.parametrize("patch", INVALID)
def test_invalid_request_is_rejected(model, patch):
    with pytest.raises(ValidationError):
        model.model_validate({"query": "synthetic test", **patch})


@pytest.mark.parametrize("endpoint", ["search", "ask"])
@pytest.mark.parametrize("patch", INVALID)
def test_routes_reject_before_any_provider_call(monkeypatch, endpoint, patch):
    monkeypatch.setattr(settings, "access_mode", "demo")
    calls = []

    def forbidden(*args, **kwargs):
        calls.append(True)
        raise AssertionError("Rejected input must never reach a provider")

    monkeypatch.setattr(rag, "search_vault", forbidden)
    monkeypatch.setattr(rag, "answer_query", forbidden)
    with TestClient(app) as client:
        response = client.post(f"/api/v1/rag/{endpoint}", json={
            "query": "synthetic test", **patch,
        })
    assert response.status_code == 422
    assert calls == []


@pytest.mark.parametrize("model", [RagSearchRequest, RagAskRequest])
def test_boundaries_preserve_routing_and_legacy_result_cap(model):
    body = model(query="x" * 4000, match_count=999, match_threshold=1,
                 vaults=["crop", "human", "custom-vault", "Rice_1", "x" * 64])
    assert len(body.query) == 4000 and body.match_count == 5
    assert body.vaults == ["crop", "human", "custom-vault", "Rice_1", "x" * 64]
    default = model(query="  synthetic test  ")
    assert default.query == "synthetic test" and default.vaults is None
    assert model(query="q", match_count=1, match_threshold=0).match_count == 1


@pytest.mark.parametrize("threshold", [float("nan"), float("inf"), -float("inf")])
def test_threshold_must_be_finite(threshold):
    with pytest.raises(ValidationError):
        RagAskRequest(query="synthetic test", match_threshold=threshold)
