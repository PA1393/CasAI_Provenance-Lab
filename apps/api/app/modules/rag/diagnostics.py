"""Operator-only, content-free vault diagnostics. No model calls or cloud writes."""

from __future__ import annotations

import argparse
import json
import re
from urllib.parse import urlsplit


def _failure(exc: Exception) -> dict:
    # Provider messages can contain request details; never include them in reports.
    code = getattr(exc, "code", None)
    if code in {"42P01", "PGRST205"}:
        return {"status": "missing", "code": "schema_missing"}
    if code in {"42883", "PGRST202"}:
        return {"status": "missing", "code": "rpc_missing"}
    return {"status": "unavailable", "code": "dependency_unavailable"}


def configuration_report(config) -> dict:
    return {
        "schema_version": "casai.operator-readiness.v1",
        "scope": "configuration_only",
        "database_credentials_present": bool(config.supabase_url and config.supabase_service_key),
        "embedding_credentials_present": bool(config.openai_api_key),
        "processor_backend": config.intake_workspace_backend,
        "access_mode": config.access_mode,
        "vault": config.default_vault,
        "live_probe_performed": False,
        "retrieval_tested": False,
        "scientifically_validated": False,
    }


def validate_probe_target(config, expected_project_ref: str) -> None:
    if not re.fullmatch(r"[a-z]{20}", expected_project_ref, re.ASCII):
        raise ValueError("Expected a Supabase project reference")
    url = urlsplit(config.supabase_url)
    if (url.scheme != "https" or url.netloc != f"{expected_project_ref}.supabase.co"
            or url.path not in {"", "/"} or url.query or url.fragment
            or config.local_database_demo or not config.supabase_service_key):
        raise ValueError("Probe target does not match the explicitly selected cloud project")


def probe_readiness(config, client, expected_project_ref: str) -> dict:
    """Only HEAD counts, bucket metadata and an empty-result, null-vector RPC call.

    The caller supplies a server client after target validation. Never expose this
    function on the public demo API: metadata is intended for the operator only.
    Counts describe the selected vault, not corpus quality or scientific accuracy.
    """
    validate_probe_target(config, expected_project_ref)
    report = configuration_report(config)
    report.update(scope="read_only_live_probe", live_probe_performed=True)
    checks = {}
    for label, table, vault_scoped, embedded in (
        ("sources", "vault_sources", False, False),
        ("chunks", "vault_chunks", True, False),
        ("embedded_chunks", "vault_chunks", True, True),
        ("demo_runs", "demo_runs", False, False),
    ):
        try:
            column = "chunk_id" if table == "vault_chunks" else (
                "run_id" if table == "demo_runs" else "source_key"
            )
            query = client.table(table).select(column, count="exact", head=True)
            if vault_scoped:
                query = query.eq("vault", config.default_vault)
            if embedded:
                query = query.not_.is_("embedding", "null")
            response = query.execute()
            if type(response.count) is not int or response.count < 0:
                raise ValueError("Invalid count")
            checks[label] = {"status": "accessible", "count": response.count}
        except Exception as exc:
            checks[label] = _failure(exc)

    try:
        response = client.rpc("match_vault_chunks", {
            "query_embedding": None, "match_threshold": 1.0,
            "match_count": 1, "vault_filter": [],
        }).execute()
        if response.data != []:
            raise ValueError("Expected no content from the empty-vault probe")
        checks["vault_rpc"] = {"status": "callable", "retrieval_tested": False}
    except Exception as exc:
        checks["vault_rpc"] = _failure(exc)

    if config.intake_workspace_backend == "supabase":
        try:
            bucket = client.storage.get_bucket(config.intake_workspace_bucket)
            safe = (bucket.id == config.intake_workspace_bucket and bucket.public is False
                    and bucket.file_size_limit == 32_000_000
                    and bucket.allowed_mime_types == ["application/octet-stream"])
            checks["processor_bucket"] = {
                "status": "metadata_matches" if safe else "configuration_mismatch",
                "object_io_tested": False, "rls_tested": False,
            }
        except Exception as exc:
            checks["processor_bucket"] = _failure(exc)
    else:
        checks["processor_bucket"] = {"status": "not_configured_for_cloud"}
    report["checks"] = checks
    return report


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--probe", action="store_true", help="Explicit read-only cloud probe")
    parser.add_argument("--expected-project-ref", help="Required with --probe; prevents misrouting")
    args = parser.parse_args(argv)
    if args.probe and not args.expected_project_ref:
        parser.error("--probe requires --expected-project-ref")
    try:
        from app.core.config import settings

        report = configuration_report(settings)
        if args.probe:
            validate_probe_target(settings, args.expected_project_ref)
            from supabase import ClientOptions, create_client

            client = create_client(settings.supabase_url, settings.supabase_service_key,
                                   options=ClientOptions(postgrest_client_timeout=10,
                                                         storage_client_timeout=10,
                                                         persist_session=False,
                                                         auto_refresh_token=False))
            report = probe_readiness(settings, client, args.expected_project_ref)
    except Exception:
        print(json.dumps({"status": "unavailable", "code": "operator_configuration_unavailable"}))
        return 2
    print(json.dumps(report, indent=2))
    if args.probe:
        allowed = {"accessible", "callable", "metadata_matches"}
        if any(check["status"] not in allowed for check in report["checks"].values()):
            return 1
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
