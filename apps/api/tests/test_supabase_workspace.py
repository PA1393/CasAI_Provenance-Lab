"""Remote I/O contract tests. No hosted keys, buckets, network or researcher data."""
from types import SimpleNamespace
from unittest.mock import MagicMock

import pytest
from fastapi.testclient import TestClient
from pydantic import ValidationError
from storage3.exceptions import StorageApiError

from app.api import dependencies
from app.core.config import Settings, settings
from app.main import app
from app.modules.information_processor.contracts import checksum
from app.modules.information_processor.supabase_workspace import SupabaseWorkspace
from app.modules.information_processor.workspace import (
    DraftNotFoundError,
    WorkspaceIntegrityError,
    WorkspaceUnavailableError,
)


class FakeStorage:
    def __init__(self):
        self.data = {}
        self.public = False
        self.upload_error = None
        self.download_error = None
        self.uploads = 0

    def get_bucket(self, bucket):
        return SimpleNamespace(id=bucket, public=self.public)

    def from_(self, bucket):
        assert bucket == "casai-processor"
        return self

    def upload(self, key, content, file_options):
        assert file_options["upsert"] == "false"
        assert file_options["content-type"] == "application/octet-stream"
        self.uploads += 1
        if self.upload_error:
            raise self.upload_error
        if key in self.data:
            raise StorageApiError("Already exists", "ResourceAlreadyExists", 409)
        self.data[key] = content

    def download(self, key):
        if self.download_error:
            raise self.download_error
        if key not in self.data:
            raise StorageApiError("Object not found", "NoSuchKey", 404)
        return self.data[key]


def remote(storage, namespace="demo"):
    return SupabaseWorkspace(storage, "casai-processor", namespace)


@pytest.mark.parametrize("kind", ["sequence", "fastq", "vcf", "reference"])
def test_all_draft_kinds_reopen_without_any_filesystem(kind, monkeypatch):
    # Reuse the same real parser fixtures exercised by the local store.
    from pathlib import Path

    from test_local_workspace import _fastq, _reference, _sequence, _vcf

    def no_disk(*args, **kwargs):
        raise AssertionError("Remote store must not use a local cache")

    monkeypatch.setattr(Path, "mkdir", no_disk)
    storage = FakeStorage()
    draft = {"sequence": _sequence, "fastq": _fastq, "vcf": _vcf,
             "reference": _reference}[kind]()
    first = remote(storage).save_draft(draft)
    assert remote(storage).load_draft(first.draft_id) == draft
    assert remote(storage).save_draft(draft) == first


def test_confirmations_guides_and_journals_survive_new_instances():
    from test_durable_sessions import plan
    from test_guide_workspace import SEQUENCE, _confirmed, _mapping

    from app.modules.guide_mapping import rank_guides
    from app.modules.simulation.durable import create_durable_session, load_session, save_session

    storage = FakeStorage()
    version = _confirmed(remote(storage))
    assert remote(storage).load_confirmed_version(version.version_id) == version
    guide_map = _mapping(version)
    remote(storage).save_guide_map(guide_map)
    ranking = rank_guides(guide_map, SEQUENCE)
    remote(storage).save_guide_ranking(ranking)
    assert remote(storage).load_guide_map(guide_map.map_id) == guide_map
    assert remote(storage).load_guide_ranking(ranking.ranking_id) == ranking
    session = create_durable_session(plan())
    identity = save_session(remote(storage), session)
    assert load_session(remote(storage), identity) == session


def test_scopes_do_not_share_objects_and_traversal_never_reaches_storage():
    storage = FakeStorage()
    one = remote(storage)
    content = b"synthetic"
    identity = checksum(content)
    one._store_artifact(identity, content)
    two = remote(storage, "users/00000000-0000-0000-0000-000000000001")
    with pytest.raises(WorkspaceIntegrityError, match="missing"):
        two.read_artifact(identity)
    for bad in ["../../escape", "sha256:" + "A" * 64, "sha256:" + "0" * 63]:
        with pytest.raises(WorkspaceIntegrityError):
            one._store_artifact(bad, content)
        with pytest.raises(WorkspaceIntegrityError):
            one.load_draft(bad)
    assert len(storage.data) == 1


@pytest.mark.parametrize("namespace", ["", "users/../demo", "users/x", "demo/x", "/demo"])
def test_rejects_noncanonical_namespaces(namespace):
    with pytest.raises(WorkspaceIntegrityError):
        remote(FakeStorage(), namespace)


def test_corruption_is_detected_and_not_overwritten():
    from test_local_workspace import _sequence
    storage = FakeStorage()
    manifest = remote(storage).save_draft(_sequence())
    key = remote(storage)._key("artifacts", manifest.artifacts[0].checksum)
    storage.data[key] = b"corrupt"
    with pytest.raises(WorkspaceIntegrityError):
        remote(storage).load_draft(manifest.draft_id)
    with pytest.raises(WorkspaceIntegrityError, match="conflicting"):
        remote(storage).save_draft(_sequence())
    assert storage.data[key] == b"corrupt"


@pytest.mark.parametrize("error", [
    StorageApiError("private provider detail", "AccessDenied", 403),
    StorageApiError("private provider detail", "NoSuchBucket", 404),
    StorageApiError("private provider detail", "EntityTooLarge", 413),
    TimeoutError("private provider detail"),
])
def test_outages_are_not_missing_objects_or_successful_writes(error):
    storage = FakeStorage()
    workspace = remote(storage)
    storage.download_error = error
    with pytest.raises(WorkspaceUnavailableError):
        workspace.load_draft("sha256:" + "0" * 64)
    storage.download_error = None
    storage.upload_error = error
    with pytest.raises(WorkspaceUnavailableError):
        workspace._store_artifact(checksum(b"test"), b"test")
    assert not storage.data


def test_public_bucket_is_refused_before_any_object_write():
    storage = FakeStorage()
    storage.public = True
    with pytest.raises(WorkspaceUnavailableError, match="private bucket"):
        remote(storage)
    assert storage.uploads == 0


def test_missing_object_is_distinct_from_missing_bucket():
    with pytest.raises(DraftNotFoundError):
        remote(FakeStorage()).load_draft("sha256:" + "0" * 64)


@pytest.mark.parametrize("updates", [
    {"supabase_url": "http://127.0.0.1:54331"}, {"supabase_url": ""},
    {"supabase_service_key": ""}, {"intake_workspace_bucket": "../public"},
    {"supabase_url": "https://name:secret@example.test"},
    {"supabase_url": "https://example.test/?key=secret"},
])
def test_cloud_configuration_fails_closed(updates):
    with pytest.raises(ValidationError):
        Settings(_env_file=None, **{"intake_workspace_backend": "supabase",
                 "supabase_url": "https://example.test", "supabase_service_key": "fixture",
                 **updates})


def test_vercel_cannot_start_with_ephemeral_workspace():
    with pytest.raises(ValidationError, match="durable Supabase"):
        Settings(_env_file=None, vercel=True, intake_workspace_backend="local")
    assert Settings(_env_file=None, vercel=True, intake_workspace_backend="supabase",
                    supabase_url="https://example.test",
                    supabase_service_key="fixture-only").intake_workspace_backend == "supabase"


def test_dependency_selects_demo_namespace_and_sanitizes_provider_errors(monkeypatch):
    storage = FakeStorage()
    factory = MagicMock(return_value=SimpleNamespace(storage=storage))
    monkeypatch.setattr(dependencies, "create_client", factory)
    monkeypatch.setattr(settings, "intake_workspace_backend", "supabase")
    monkeypatch.setattr(settings, "intake_workspace_bucket", "casai-processor")
    monkeypatch.setattr(settings, "access_mode", "demo")
    assert dependencies.get_intake_workspace().namespace == "demo"
    assert factory.call_args.kwargs["options"].persist_session is False
    storage.public = True
    result = TestClient(app).post("/api/v1/intake/research-drafts", json={})
    assert result.status_code == 503
    assert result.json() == {"detail": {"code": "processor_storage_unavailable"}}
    assert "private provider" not in result.text


def test_scenes_and_plans_use_the_same_remote_store_across_api_clients(monkeypatch):
    from test_scene_manifest_api import _request as scene_request
    from test_simulation_plan_api import _mapping
    from test_simulation_plan_api import _request as plan_request

    storage = FakeStorage()
    # A new workspace object on EVERY request models separate serverless workers.
    app.dependency_overrides[dependencies.get_intake_workspace] = lambda: remote(storage)
    try:
        scene = TestClient(app).post("/api/v1/scene-manifests",
                                    json=scene_request(remote(storage)))
        assert scene.status_code == 201
        scene_id = scene.json()["scene_id"]
        assert TestClient(app).get(f"/api/v1/scene-manifests/{scene_id}").json() == scene.json()
        confirmed, mapped = _mapping(TestClient(app))
        plan = TestClient(app).post("/api/v1/simulation-plans",
                                   json=plan_request(confirmed, mapped))
        assert plan.status_code == 201
        plan_id = plan.json()["plan_id"]
        assert TestClient(app).get(f"/api/v1/simulation-plans/{plan_id}").json() == plan.json()
    finally:
        app.dependency_overrides.pop(dependencies.get_intake_workspace, None)


def test_confirmed_run_input_handoff_across_fresh_http_clients(monkeypatch):
    from test_guide_workspace import SEQUENCE

    from app.modules.information_processor import handoff
    from app.modules.research_objects import service

    storage = FakeStorage()
    monkeypatch.setattr(settings, "intake_workspace_backend", "supabase")
    monkeypatch.setattr(settings, "access_mode", "demo")
    monkeypatch.setattr(settings, "intake_workspace_bucket", "casai-processor")
    monkeypatch.setattr(dependencies, "create_client",
                        lambda *a, **kw: SimpleNamespace(storage=storage))
    rows = {}

    class Database:
        def table(self, name):
            assert name == "research_objects"
            return self

        def insert(self, payload):
            self.payload = payload
            return self

        def execute(self):
            row = {"created_at": "2026-11-17", **self.payload}
            rows[row["research_object_id"]] = row
            return SimpleNamespace(data=[row])

    monkeypatch.setattr(service, "get_supabase", Database)
    monkeypatch.setattr(handoff, "get_research_object", rows.get)
    draft = TestClient(app).post("/api/v1/intake/research-drafts", json={
        "input_method": "fasta", "molecule_type": "DNA", "content": f">test\n{SEQUENCE}\n",
    })
    assert draft.status_code == 201
    data = draft.json()
    confirmed = TestClient(app).post(
        f"/api/v1/intake/research-drafts/{data['draft_id']}/confirm", json={
            "expected_normalized_checksum": data["draft"]["normalized_checksum"],
            "expected_artifact_checksum": data["draft"]["artifact_checksum"],
            "actor_id": "synthetic-unverified-reviewer", "decision": "approve",
            "acknowledged_warning_codes": sorted({w["code"] for w in data["draft"]["warnings"]}),
        })
    assert confirmed.status_code == 201
    version_id = confirmed.json()["version_id"]
    path = f"/api/v1/intake/confirmed-versions/{version_id}/research-objects"
    prepared = TestClient(app).post(path, json={"record_id": "test", "name": "Synthetic handoff"})
    assert prepared.status_code == 200
    assert prepared.json()["sequence"] == SEQUENCE
    handoff.validate_run_source(prepared.json(), remote(storage))
    assert len(rows) == 1
    repeated = TestClient(app).post(path, json={"record_id": "test", "name": "Repeat"})
    assert repeated.status_code == 200
    assert len(rows) == 1
    downloaded = TestClient(app).get(f"/api/v1/intake/confirmed-versions/{version_id}/fasta")
    assert downloaded.status_code == 200


def test_real_storage_sdk_upload_headers_and_binary_roundtrip():
    from email import message_from_bytes
    from email.policy import default

    import httpx
    from storage3 import SyncStorageClient

    objects = {}

    def server(request):
        assert request.url.host == "storage.test"
        assert request.headers["authorization"] == "Bearer synthetic-fixture-key"
        if request.url.path == "/storage/v1/bucket/casai-processor":
            return httpx.Response(200, json={
                "id": "casai-processor", "name": "casai-processor", "owner": "fixture",
                "public": False, "created_at": "2026-11-17T00:00:00Z",
                "updated_at": "2026-11-17T00:00:00Z", "file_size_limit": 32_000_000,
                "allowed_mime_types": ["application/octet-stream"],
            })
        key = request.url.path.removeprefix("/storage/v1/object/casai-processor/")
        assert key.startswith("demo/")
        if request.method == "POST":
            assert request.headers["x-upsert"] == "false"
            if key in objects:
                return httpx.Response(409, json={"statusCode": "409",
                    "error": "ResourceAlreadyExists", "message": "Already exists"})
            message = message_from_bytes(
                f"Content-Type: {request.headers['content-type']}\r\n\r\n".encode()
                + request.content, policy=default)
            objects[key] = next(part.get_payload(decode=True) for part in message.iter_parts()
                                if part.get_filename())
            return httpx.Response(200, json={"Key": key})
        assert request.method == "GET"
        return httpx.Response(200, content=objects[key])

    transport = httpx.MockTransport(server)
    with httpx.Client(transport=transport) as http:
        storage = SyncStorageClient("https://storage.test/storage/v1/",
            headers={"Authorization": "Bearer synthetic-fixture-key"}, http_client=http)
        content = b"synthetic\x00\xff\r\n"
        identity = checksum(content)
        remote(storage)._store_artifact(identity, content)
        assert remote(storage).read_artifact(identity) == content
        remote(storage)._store_artifact(identity, content)
        assert len(objects) == 1


def test_remote_byte_budget_and_legacy_error_codes(monkeypatch):
    from app.modules.information_processor import supabase_workspace as module

    monkeypatch.setattr(module, "MAX_OBJECT_BYTES", 4)
    storage = FakeStorage()
    with pytest.raises(WorkspaceIntegrityError, match="byte budget"):
        remote(storage)._store_artifact(checksum(b"12345"), b"12345")
    assert storage.uploads == 0
    identity = checksum(b"1234")
    remote(storage)._store_artifact(identity, b"1234")
    with pytest.raises(WorkspaceIntegrityError, match="byte budget"):
        remote(storage).read_artifact(identity, max_bytes=3)
    storage.download_error = StorageApiError("Object not found", "not_found", 400)
    with pytest.raises(DraftNotFoundError):
        remote(storage).load_draft(identity)
    storage.download_error = StorageApiError("Bucket not found", "not_found", 400)
    with pytest.raises(WorkspaceUnavailableError):
        remote(storage).load_draft(identity)


def test_interrupted_save_is_reported_honestly_and_manual_retry_is_immutable(monkeypatch):
    storage = FakeStorage()
    storage.download_error = TimeoutError("credential=private-upstream-detail")
    app.dependency_overrides[dependencies.get_intake_workspace] = lambda: remote(storage)
    body = {"input_method": "fasta", "content": ">synthetic\nACGT\n", "molecule_type": "DNA"}
    try:
        result = TestClient(app).post("/api/v1/intake/research-drafts", json=body)
        assert result.status_code == 503
        assert result.json() == {"detail": {"code": "processor_storage_unavailable"}}
        assert "private-upstream" not in result.text
        assert len(storage.data) == 1  # An interrupted verification can leave an orphan.
        original = dict(storage.data)
        storage.download_error = None
        repeated = TestClient(app).post("/api/v1/intake/research-drafts", json=body)
        assert repeated.status_code == 201
        assert all(storage.data[key] == value for key, value in original.items())
    finally:
        app.dependency_overrides.pop(dependencies.get_intake_workspace, None)


def test_account_scope_comes_only_from_verified_server_identity(monkeypatch):
    from app.core.auth import Identity, current_identity

    monkeypatch.setattr(settings, "intake_workspace_backend", "supabase")
    monkeypatch.setattr(settings, "access_mode", "accounts")
    monkeypatch.setattr(dependencies, "create_client",
                        lambda *a, **kw: SimpleNamespace(storage=FakeStorage()))
    marker = current_identity.set(None)
    try:
        with pytest.raises(WorkspaceUnavailableError, match="authenticated"):
            dependencies.get_intake_workspace()
        identity = "00000000-0000-0000-0000-000000000001"
        current_identity.set(Identity(identity, "user-token-not-a-storage-key"))
        assert dependencies.get_intake_workspace().namespace == f"users/{identity}"
    finally:
        current_identity.reset(marker)
