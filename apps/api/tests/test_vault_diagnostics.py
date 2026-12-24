import json
from types import SimpleNamespace
from unittest.mock import MagicMock

import pytest

from app.modules.rag.diagnostics import configuration_report, probe_readiness, validate_probe_target

PROJECT = "a" * 20


def config(**changes):
    values = dict(supabase_url=f"https://{PROJECT}.supabase.co", supabase_service_key="fixture",
                  openai_api_key="fixture", intake_workspace_backend="supabase",
                  intake_workspace_bucket="casai-processor", default_vault="crop",
                  access_mode="demo", local_database_demo=False)
    return SimpleNamespace(**(values | changes))


def client():
    fake = MagicMock()
    query = fake.table.return_value.select.return_value
    query.eq.return_value = query
    query.not_.is_.return_value = query
    query.execute.return_value = SimpleNamespace(count=0)
    fake.rpc.return_value.execute.return_value = SimpleNamespace(data=[])
    fake.storage.get_bucket.return_value = SimpleNamespace(
        id="casai-processor", public=False, file_size_limit=32_000_000,
        allowed_mime_types=["application/octet-stream"],
    )
    return fake


def test_config_only_never_claims_readiness_or_discloses_credentials():
    value = configuration_report(config())
    assert value["scope"] == "configuration_only"
    assert value["retrieval_tested"] is False
    assert value["live_probe_performed"] is False
    assert "fixture" not in json.dumps(value)


@pytest.mark.parametrize("changes", [
    {"supabase_url": "https://other.supabase.co"},
    {"supabase_url": f"http://{PROJECT}.supabase.co"},
    {"supabase_url": f"https://{PROJECT}.supabase.co/path"},
    {"supabase_url": f"https://{PROJECT}.supabase.co?query=yes"},
    {"local_database_demo": True}, {"supabase_service_key": ""},
])
def test_wrong_probe_target_is_rejected_before_network(changes):
    fake = client()
    with pytest.raises(ValueError):
        probe_readiness(config(**changes), fake, PROJECT)
    assert not fake.mock_calls


def test_bad_project_reference_is_rejected():
    with pytest.raises(ValueError):
        validate_probe_target(config(), "../other")


def test_probe_requests_no_document_text_or_model_embeddings():
    fake = client()
    report = probe_readiness(config(), fake, PROJECT)
    assert report["checks"]["embedded_chunks"] == {"status": "accessible", "count": 0}
    assert report["checks"]["processor_bucket"]["rls_tested"] is False
    assert report["scientifically_validated"] is False
    assert report["retrieval_tested"] is False
    for table in fake.table.call_args_list:
        assert table.args[0] in {"vault_sources", "vault_chunks", "demo_runs"}
    for select in fake.table.return_value.select.call_args_list:
        assert select.kwargs == {"count": "exact", "head": True}
        assert select.args[0] in {"source_key", "chunk_id", "run_id"}
    fake.rpc.assert_called_once_with("match_vault_chunks", {
        "query_embedding": None, "match_threshold": 1.0,
        "match_count": 1, "vault_filter": [],
    })
    assert "fixture" not in json.dumps(report)


def test_schema_failures_are_sanitized_and_do_not_hide_other_checks():
    class Missing(Exception):
        code = "42P01"

    fake = client()
    fake.table.return_value.select.side_effect = Missing("private provider body")
    report = probe_readiness(config(), fake, PROJECT)
    assert report["checks"]["sources"] == {"status": "missing", "code": "schema_missing"}
    assert report["checks"]["vault_rpc"]["status"] == "callable"
    assert "private provider body" not in json.dumps(report)


def test_invalid_counts_and_unexpected_rpc_content_are_not_accepted_or_returned():
    fake = client()
    fake.table.return_value.select.return_value.execute.return_value.count = True
    fake.rpc.return_value.execute.return_value.data = [{"chunk_text": "private content"}]
    report = probe_readiness(config(), fake, PROJECT)
    assert report["checks"]["chunks"]["status"] == "unavailable"
    assert report["checks"]["vault_rpc"]["status"] == "unavailable"
    assert "private content" not in json.dumps(report)


def test_public_or_misconfigured_bucket_cannot_be_reported_matching():
    fake = client()
    fake.storage.get_bucket.return_value.public = True
    report = probe_readiness(config(), fake, PROJECT)
    assert report["checks"]["processor_bucket"]["status"] == "configuration_mismatch"
