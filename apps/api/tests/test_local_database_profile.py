from unittest.mock import MagicMock

import pytest
from pydantic import ValidationError

from app import db
from app.api.dependencies import get_storage_backend
from app.core.config import Settings, settings


@pytest.mark.parametrize("changes", [
    {"supabase_url": "https://example.test"},
    {"supabase_url": "http://localhost.example.test"},
    {"supabase_url": "http://user:password@127.0.0.1"},
    {"supabase_url": "http://127.0.0.1/path"},
    {"supabase_url": "http://127.0.0.1/?key=value"},
    {"access_mode": "accounts"},
    {"environment": "production", "cors_origin": "https://example.test",
     "rate_limit_requests_per_minute": 10},
])
def test_local_profile_rejects_remote_or_non_demo_config(changes):
    values = {"_env_file": None, "local_database_demo": True,
              "supabase_url": "http://127.0.0.1:54331", **changes}
    with pytest.raises(ValidationError):
        Settings(**values)


def test_explicit_local_profile_uses_only_demo_schema(monkeypatch):
    config = Settings(_env_file=None, local_database_demo=True, supabase_url="http://127.0.0.1:54331")
    monkeypatch.setattr(settings, "local_database_demo", config.local_database_demo)
    monkeypatch.setattr(settings, "access_mode", "demo")
    monkeypatch.setattr(settings, "supabase_url", config.supabase_url)
    monkeypatch.setattr(settings, "supabase_service_key", "fixture-only")
    captured = {}
    client = MagicMock()

    def factory(url, key, **kwargs):
        captured.update(kwargs)
        return client

    monkeypatch.setattr(db, "create_client", factory)
    db.get_supabase().table("runs")
    assert captured["options"].schema == "casai_demo_api"
    client.table.assert_called_once_with("demo_runs")
    assert get_storage_backend() == "local_postgres"


def test_missing_input_accepts_empty_optional_single_response(monkeypatch):
    from app.modules.research_objects import service

    client = MagicMock()
    selected = client.table.return_value.select.return_value.eq.return_value
    selected.maybe_single.return_value.execute.return_value = None
    monkeypatch.setattr(service, "get_supabase", lambda: client)
    assert service.get_research_object("00000000-0000-0000-0000-000000000000") is None
