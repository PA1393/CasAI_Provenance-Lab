from hashlib import sha256

import pytest
from pydantic import ValidationError

from app.modules.rag.source_manifest import EmbeddingSpec, SourceManifest, preflight_sources

CONTENT = b"Synthetic source bytes, not biological reference data."


def manifest(**changes):
    data = {
        "source_id": "synthetic-1", "source_type": "reference_sequence",
        "organism": "synthetic test organism", "source_version": "fixture-v1",
        "reference_accession": "FIXTURE.1", "assembly_accession": "FIXTURE_ASSEMBLY.1",
        "source_url": "https://example.test/reference",
        "content_checksum": "sha256:" + sha256(CONTENT).hexdigest(),
        "retrieved_at": "2026-11-27T00:00:00Z", "intended_use": "retrieval",
        "rights_status": "approved", "permitted_uses": ["retrieval"],
        "license_identifier": "synthetic-test-permission-not-a-real-license",
        "permission_evidence_url": "https://example.test/permission",
        "reviewer_label": "unverified-fixture-reviewer", "reviewed_at": "2026-11-27T00:00:00Z",
    }
    return SourceManifest.model_validate(data | changes)


def codes(report):
    return {issue.code for issue in report.issues}


def test_preflight_checks_bytes_but_cannot_grant_real_permission():
    report = preflight_sources([manifest()], {"synthetic-1": CONTENT})
    assert report.passed
    assert report.authorizes_import is False
    assert report.rights_independently_verified is False
    assert report.scientific_accuracy_validated is False


@pytest.mark.parametrize("change,expected", [
    ({"rights_status": "unreviewed"}, "rights_not_approved"),
    ({"rights_status": "denied"}, "rights_not_approved"),
    ({"license_identifier": None}, "rights_evidence_incomplete"),
    ({"permission_evidence_url": None}, "rights_evidence_incomplete"),
    ({"reviewer_label": None}, "rights_evidence_incomplete"),
    ({"reviewed_at": None}, "rights_evidence_incomplete"),
    ({"permitted_uses": ["evaluation"]}, "intended_use_not_permitted"),
    ({"reference_accession": None}, "reference_accession_required"),
])
def test_missing_rights_and_reference_metadata_block_preflight(change, expected):
    report = preflight_sources([manifest(**change)], {"synthetic-1": CONTENT})
    assert not report.passed
    assert expected in codes(report)


@pytest.mark.parametrize("content", [None, b"", "not bytes", b"tampered"])
def test_missing_invalid_or_tampered_content_never_passes(content):
    assert not preflight_sources([manifest()], {"synthetic-1": content}).passed


def test_duplicate_conflicts_and_unmanifested_payloads_are_blocked():
    sources = [manifest(), manifest(source_version="conflicting-version")]
    report = preflight_sources(sources, {"synthetic-1": CONTENT, "extra": b"test"})
    assert {"duplicate_source_id", "unmanifested_content"} <= codes(report)


def test_reference_binding_is_explicit_and_exact():
    report = preflight_sources([manifest()], {"synthetic-1": CONTENT}, expected_assembly="OTHER.1")
    assert "assembly_mismatch" in codes(report)
    assert preflight_sources([manifest()], {"synthetic-1": CONTENT}).passed


def test_mixed_model_or_dimensions_cannot_be_declared_compatible():
    expected = EmbeddingSpec(model="fixture-embedding-v1", dimensions=1536)
    for embedded in [None, {"model": "other-model", "dimensions": 1536},
                     {"model": "fixture-embedding-v1", "dimensions": 768}]:
        report = preflight_sources([manifest(embedding=embedded)], {"synthetic-1": CONTENT},
                                   expected_embedding=expected)
        assert "embedding_spec_mismatch" in codes(report)
    assert preflight_sources([manifest(embedding=expected)], {"synthetic-1": CONTENT},
                             expected_embedding=expected).passed


def test_no_sources_or_oversized_batches_cannot_pass():
    assert not preflight_sources([], {}).passed
    assert codes(preflight_sources([manifest()] * 129, {})) == {"source_count_limit"}


def test_oversized_source_is_rejected_before_hashing():
    report = preflight_sources([manifest()], {"synthetic-1": b"x" * 32_000_001})
    assert "content_byte_budget_exceeded" in codes(report)
    assert "checksum_mismatch" not in codes(report)


@pytest.mark.parametrize("changes", [
    {"source_url": "http://example.test/reference"},
    {"source_url": "https://example.test/reference?temporary=yes"},
    {"source_url": "https://example.test/reference#fragment"},
    {"organism": " "}, {"source_version": " "}, {"source_id": "../escape"},
    {"retrieved_at": "2026-11-27T00:00:00"}, {"content_checksum": "0" * 64},
    {"embedding": {"model": "fixture", "dimensions": True}},
    {"unexpected": "field"},
])
def test_malformed_manifests_are_rejected(changes):
    with pytest.raises(ValidationError):
        manifest(**changes)
