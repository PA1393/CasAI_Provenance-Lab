"""Offline import preflight only. No downloads, indexing, authorization or model calls."""

from __future__ import annotations

from collections.abc import Mapping, Sequence
from hashlib import sha256
from typing import Literal

from pydantic import AwareDatetime, BaseModel, ConfigDict, Field, HttpUrl, field_validator

Use = Literal["retrieval", "evaluation", "training", "redistribution"]


class EmbeddingSpec(BaseModel):
    model_config = ConfigDict(extra="forbid", str_strip_whitespace=True)
    model: str = Field(min_length=1, max_length=128)
    dimensions: int = Field(strict=True, ge=1, le=65_536)


class SourceManifest(BaseModel):
    model_config = ConfigDict(extra="forbid", str_strip_whitespace=True)
    schema_version: Literal["casai.vault-source.v1"] = "casai.vault-source.v1"
    source_id: str = Field(pattern=r"^[A-Za-z0-9][A-Za-z0-9_.-]{0,127}$")
    source_type: Literal[
        "reference_sequence", "annotation", "curated_document",
        "experimental_dataset", "molecular_structure",
    ]
    organism: str = Field(min_length=1, max_length=256)
    source_version: str = Field(min_length=1, max_length=256)
    reference_accession: str | None = Field(default=None, min_length=1, max_length=256)
    assembly_accession: str | None = Field(default=None, min_length=1, max_length=256)
    source_url: HttpUrl
    content_checksum: str = Field(pattern=r"^sha256:[0-9a-f]{64}$")
    retrieved_at: AwareDatetime
    intended_use: Use
    rights_status: Literal["unreviewed", "approved", "denied"] = "unreviewed"
    permitted_uses: list[Use] = Field(default_factory=list, max_length=4)
    license_identifier: str | None = Field(default=None, min_length=1, max_length=256)
    permission_evidence_url: HttpUrl | None = None
    reviewer_label: str | None = Field(default=None, min_length=1, max_length=128)
    reviewed_at: AwareDatetime | None = None
    embedding: EmbeddingSpec | None = None

    @field_validator("source_url", "permission_evidence_url")
    @classmethod
    def canonical_public_url(cls, url: HttpUrl | None) -> HttpUrl | None:
        # A citation is not a credential-bearing or expiring download URL.
        if url is not None and (url.scheme != "https" or url.username or url.password
                                or url.query or url.fragment):
            raise ValueError("Use a canonical HTTPS source URL without credentials or parameters")
        return url


class PreflightIssue(BaseModel):
    source_id: str | None = None
    code: str


class PreflightReport(BaseModel):
    schema_version: Literal["casai.vault-preflight.v1"] = "casai.vault-preflight.v1"
    source_count: int
    passed: bool
    issues: list[PreflightIssue]
    # Passing this offline check must never masquerade as trusted approval.
    authorizes_import: Literal[False] = False
    rights_independently_verified: Literal[False] = False
    scientific_accuracy_validated: Literal[False] = False


def preflight_sources(
    manifests: Sequence[SourceManifest],
    content_by_source: Mapping[str, bytes],
    *,
    expected_embedding: EmbeddingSpec | None = None,
    expected_assembly: str | None = None,
) -> PreflightReport:
    """Inspect supplied bytes and declared review evidence, never external resources.

    Reviewed labels are untrusted documentary metadata, not a server identity or
    legal determination. Real ingestion requires a separate trusted approval gate.
    Multiple species/assemblies may exist in a corpus; an assembly constraint is
    applied only when the caller explicitly binds this batch to one reference.
    """
    issues: list[PreflightIssue] = []

    def issue(code: str, source: SourceManifest | None = None) -> None:
        issues.append(PreflightIssue(source_id=source.source_id if source else None, code=code))

    if not manifests or len(manifests) > 128:
        issue("source_count_limit")
        return PreflightReport(source_count=len(manifests), passed=False, issues=issues)
    seen: set[str] = set()
    total_bytes = 0
    for source in manifests:
        if source.source_id in seen:
            issue("duplicate_source_id", source)
        seen.add(source.source_id)
        if source.rights_status != "approved":
            issue("rights_not_approved", source)
        if not (source.license_identifier and source.permission_evidence_url
                and source.reviewer_label and source.reviewed_at):
            issue("rights_evidence_incomplete", source)
        if source.intended_use not in source.permitted_uses:
            issue("intended_use_not_permitted", source)
        if source.source_type in {"reference_sequence", "annotation", "molecular_structure"}:
            if not source.reference_accession:
                issue("reference_accession_required", source)
        if expected_assembly and source.source_type in {"reference_sequence", "annotation"}:
            if source.assembly_accession != expected_assembly:
                issue("assembly_mismatch", source)
        if expected_embedding is not None and source.embedding != expected_embedding:
            issue("embedding_spec_mismatch", source)
        content = content_by_source.get(source.source_id)
        if not isinstance(content, bytes) or not content:
            issue("content_missing_or_invalid", source)
            continue
        total_bytes += len(content)
        if len(content) > 32_000_000 or total_bytes > 64_000_000:
            issue("content_byte_budget_exceeded", source)
            continue
        if "sha256:" + sha256(content).hexdigest() != source.content_checksum:
            issue("checksum_mismatch", source)
    if set(content_by_source) - seen:
        issue("unmanifested_content")
    return PreflightReport(source_count=len(manifests), passed=not issues, issues=issues)
