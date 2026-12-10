"""Synthetic HTTP wiring rehearsal, NOT hosted storage, SQL/RLS or scientific validation."""

import hashlib
import json
from copy import deepcopy
from types import SimpleNamespace
from uuid import uuid4

import pytest
from fastapi.testclient import TestClient
from test_supabase_workspace import FakeStorage, remote

from app.api.dependencies import get_intake_workspace
from app.core.config import settings
from app.db import DEMO_TABLES, DemoDatabase
from app.main import app
from app.modules.provenance import service as provenance
from app.modules.research_objects import service as research
from app.modules.results import service as results
from app.modules.runs import service as runs


class MemoryDatabase:
    """Only the query operations used here; deliberately does not emulate PostgreSQL."""

    def __init__(self):
        self.rows = {name: [] for name in DEMO_TABLES.values()}

    def table(self, name):
        assert name in self.rows, "Demo access must not use legacy/personal tables"
        return MemoryQuery(self.rows[name], name)


class MemoryQuery:
    def __init__(self, rows, name):
        self.rows, self.name = rows, name
        self.operation, self.payload = "select", None
        self.filters, self.sort = [], None
        self.single = False

    def select(self, columns):
        assert columns == "*"
        return self

    def insert(self, payload):
        self.operation, self.payload = "insert", deepcopy(payload)
        return self

    def update(self, payload):
        self.operation, self.payload = "update", deepcopy(payload)
        return self

    def eq(self, key, value):
        self.filters.append((key, value))
        return self

    def order(self, key, **kwargs):
        self.sort = (key, kwargs.get("desc", False))
        return self

    def maybe_single(self):
        self.single = True
        return self

    def execute(self):
        if self.operation == "insert":
            id_column = {
                "demo_research_objects": "research_object_id", "demo_runs": "run_id",
                "demo_results": "result_id", "demo_provenance_events": "event_id",
            }[self.name]
            row = {"created_at": "2026-11-27T00:00:00+00:00", "completed_at": None,
                   id_column: str(uuid4()), **self.payload}
            self.rows.append(row)
            return SimpleNamespace(data=[deepcopy(row)])
        matches = [row for row in self.rows
                   if all(row.get(key) == value for key, value in self.filters)]
        if self.operation == "update":
            for row in matches:
                row.update(self.payload)
        if self.sort:
            key, descending = self.sort
            matches = sorted(matches, key=lambda row: row[key], reverse=descending)
        assert not self.single or len(matches) <= 1
        return SimpleNamespace(data=deepcopy((matches[0] if matches else None)
                                            if self.single else matches))


@pytest.fixture
def offline(monkeypatch):
    database, storage = MemoryDatabase(), FakeStorage()
    wrapped = DemoDatabase(database)
    for module in (research, runs, results, provenance):
        monkeypatch.setattr(module, "get_supabase", lambda: wrapped)
    monkeypatch.setattr(settings, "access_mode", "demo")

    def forbidden(*args, **kwargs):
        raise AssertionError("This rule-based acceptance test must not invoke AI or live clients")

    monkeypatch.setattr(runs, "resolve_edit_spec", forbidden)
    # Unexpected direct client construction must fail rather than reach the network.
    monkeypatch.setattr("app.db.create_client", forbidden)
    def workspace():
        return remote(storage)

    monkeypatch.setattr(runs, "get_intake_workspace", workspace)
    previous = dict(app.dependency_overrides)
    app.dependency_overrides[get_intake_workspace] = workspace
    try:
        yield database, storage
    finally:
        app.dependency_overrides.clear()
        app.dependency_overrides.update(previous)


def prepare(sequence):
    # Each HTTP client/workspace is fresh, but shares the explicitly fake providers.
    with TestClient(app) as client:
        response = client.post("/api/v1/intake/research-drafts", json={
            "input_method": "fasta", "content": f">synthetic\n{sequence}\n",
            "molecule_type": "DNA", "rna_to_dna": False,
        })
        assert response.status_code == 201, response.text
        draft = response.json()
        response = client.post(
            f"/api/v1/intake/research-drafts/{draft['draft_id']}/confirm", json={
                "expected_normalized_checksum": draft["draft"]["normalized_checksum"],
                "expected_artifact_checksum": draft["draft"]["artifact_checksum"],
                "actor_id": "synthetic-software-test", "decision": "approve",
                "acknowledged_warning_codes": sorted({
                    warning["code"] for warning in draft["draft"]["warnings"]}),
            })
        assert response.status_code == 201, response.text
        version = response.json()["version_id"]
    with TestClient(app) as client:
        fasta = client.get(f"/api/v1/intake/confirmed-versions/{version}/fasta")
        assert fasta.status_code == 200
        body = fasta.json()
        assert body["checksum"] == "sha256:" + hashlib.sha256(body["content"].encode()).hexdigest()
        response = client.post(
            f"/api/v1/intake/confirmed-versions/{version}/research-objects",
            json={"record_id": "synthetic", "name": "Synthetic software rehearsal"})
        assert response.status_code == 200, response.text
        research_object = response.json()
        assert research_object["sequence"] == sequence
        assert research_object["confirmed_version_id"] == version
        return research_object


@pytest.mark.parametrize("mode,index,base", [("demo_cbe", 7, "T"), ("demo_abe", 6, "G")])
def test_confirm_handoff_run_reopen_and_checksum_export(offline, mode, index, base):
    sequence = "TTACGTACGTACGTACGTACGTCGGTT"
    source = prepare(sequence)
    with TestClient(app) as client:
        response = client.post("/api/v1/runs", json={
            "research_object_id": source["research_object_id"],
            "prompt": "Synthetic software rehearsal only", "execution_mode": mode})
        assert response.status_code == 201, response.text
        run = response.json()
        assert run["status"] == "completed" and run["failure"] is None
    with TestClient(app) as client:
        reopened = client.get(f"/api/v1/runs/{run['run_id']}")
        assert reopened.status_code == 200 and reopened.json() == run
        response = client.get(f"/api/v1/runs/{run['run_id']}/export")
        assert response.status_code == 200, response.text
        package = response.json()
        documents = {}
        for file in package["files"]:
            content = file["content"].encode("utf-8")
            assert len(content) == file["byte_length"]
            assert hashlib.sha256(content).hexdigest() == file["sha256"]
            documents[file["path"]] = json.loads(content)
        assert set(documents) == {"run.json", "input.json", "results.json", "provenance.json"}
        assert documents["input.json"]["confirmed_version_id"] == source["confirmed_version_id"]
        assert documents["input.json"]["sequence"] == sequence
        outcome, = documents["results.json"]
        assert outcome["edited_sequence"] == sequence[:index] + base + sequence[index + 1:]
        assert outcome["edit_summary"] and "No AI or retrieval" in outcome["notes"]
        events = documents["provenance.json"]
        assert [event["event_type"] for event in events] == [
            "input_validated", "intent_resolved", "schema_validated",
            "simulation_executed", "edit_scored", "results_packaged"]
        assert all(event["run_id"] == run["run_id"] for event in events)
        assert events[0]["payload"]["confirmed_version_id"] == source["confirmed_version_id"]
        assert package["rights"]["commercial_reuse_authorized"] is False
        assert client.get(f"/api/v1/runs/{run['run_id']}/export").json() == package


def test_no_compatible_site_exports_named_failure_without_results(offline):
    source = prepare("AT" * 20)
    with TestClient(app) as client:
        response = client.post("/api/v1/runs", json={
            "research_object_id": source["research_object_id"],
            "prompt": "Synthetic no-PAM test", "execution_mode": "demo_cbe"})
        assert response.status_code == 201, response.text
        run = response.json()
        assert run["status"] == "failed"
        assert run["failure"]["stage"] == "extract"
        assert run["failure"]["code"] == "no_compatible_site"
        exported = client.get(f"/api/v1/runs/{run['run_id']}/export")
        assert exported.status_code == 200
        documents = {file["path"]: json.loads(file["content"])
                     for file in exported.json()["files"]}
        assert documents["results.json"] == []
        assert documents["provenance.json"][-1]["stage_status"] == "failed"


def test_replaced_confirmed_sequence_is_rejected_before_run_insert(offline):
    database, _ = offline
    source = prepare("TTACGTACGTACGTACGTACGTCGGTT")
    database.rows["demo_research_objects"][0]["sequence"] = "A" * 29
    with TestClient(app) as client:
        response = client.post("/api/v1/runs", json={
            "research_object_id": source["research_object_id"],
            "prompt": "Synthetic tampering test", "execution_mode": "demo_cbe"})
        assert response.status_code == 409
        assert "no run was submitted" in response.text
    assert database.rows["demo_runs"] == []
    assert database.rows["demo_results"] == []
