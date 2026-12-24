from typing import Annotated

from pydantic import BaseModel, ConfigDict, Field, StringConstraints, field_validator

from app.core.config import settings

_MAX_MATCH_COUNT = 5
VaultName = Annotated[str, StringConstraints(
    strip_whitespace=True, min_length=1, max_length=64,
    pattern=r"^[A-Za-z0-9][A-Za-z0-9_-]*$",
)]


class RagSearchRequest(BaseModel):
    model_config = ConfigDict(str_strip_whitespace=True)
    query: str = Field(min_length=1, max_length=4000)
    match_count: int = Field(default=3, strict=True, ge=1)
    match_threshold: float = Field(
        default=settings.rag_match_threshold, ge=0.0, le=1.0, allow_inf_nan=False,
    )
    # Omit to route to the configured default; this does not prove corpus readiness.
    # Pass explicitly to override routing and search specific vault(s).
    vaults: list[VaultName] | None = Field(default=None, min_length=1, max_length=5)

    @field_validator("match_count")
    @classmethod
    def cap_match_count(cls, v: int) -> int:
        return min(v, _MAX_MATCH_COUNT)

class RagChunk(BaseModel):
    chunk_id: str
    source_key: str
    chunk_text: str
    metadata: dict | None = None
    similarity: float
    source_path: str | None = None
    source_url: str | None = None
    source_title: str | None = None
    source_type: str | None = None
    vault: str | None = None

class RagSearchResponse(BaseModel):
    items: list[RagChunk]

class RagAskRequest(RagSearchRequest):
    """Same fields and validation as RagSearchRequest; kept as its own
    type so the /rag/ask endpoint has a distinct schema to evolve
    independently if needed."""

class RagAskResponse(BaseModel):
    # Public strict calls return null only for a successful empty retrieval;
    # configuration/provider failures use a separate sanitized HTTP 503 response.
    answer: str | None
    sources: list[RagChunk]
