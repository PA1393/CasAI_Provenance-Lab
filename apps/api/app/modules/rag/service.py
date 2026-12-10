from __future__ import annotations

import logging
import math

from openai import OpenAI

from app.core.config import settings
from app.db import BackendSetupError, get_supabase
from app.schemas.rag import RagChunk, RagSearchRequest

logger = logging.getLogger(__name__)


class VaultSearchError(ValueError):
    def __init__(self, code: str):
        self.code = code
        super().__init__(code)


def embed_query(text: str) -> list[float] | None:
    if not settings.openai_api_key:
        logger.warning("OPENAI_API_KEY not set — RAG search skipped")
        return None
    try:
        client = OpenAI(api_key=settings.openai_api_key)
        response = client.embeddings.create(model="text-embedding-3-small", input=text)
        return response.data[0].embedding
    except Exception as exc:
        logger.warning("query embedding failed (%s)", type(exc).__name__)
        return None


def select_vaults(query: str) -> list[str]:
    """
    Decide which vault(s) a prompt should be searched against.

    Return the configured vault without a model call. Routing to a name does not
    establish that the current project's vault schema or corpus exists.
    """
    return [settings.default_vault]


def search_vault(
    query: str,
    match_count: int = 3,
    match_threshold: float = settings.rag_match_threshold,
    vaults: list[str] | None = None,
    strict: bool = False,
) -> list[dict]:
    if strict and not settings.openai_api_key:
        raise VaultSearchError("vault_not_configured")
    if vaults is None:
        vaults = select_vaults(query)

    try:
        if strict:
            # Assisted runs also call this helper directly, bypassing HTTP schema
            # validation. Apply the same bounds to both entry points.
            request = RagSearchRequest(query=query, match_count=match_count,
                                       match_threshold=match_threshold, vaults=vaults)
            query, match_count = request.query, request.match_count
            match_threshold, vaults = request.match_threshold, request.vaults
            # Resolve local DB configuration before spending an embedding request.
            supabase = get_supabase()
        embedding = embed_query(query)
        if embedding is None:
            if strict:
                raise VaultSearchError("vault_unavailable")
            return []
        if strict:
            if (not isinstance(embedding, list) or len(embedding) != 1536
                    or any(type(value) not in (int, float) or not math.isfinite(value)
                           for value in embedding)
                    or not any(embedding)):
                raise ValueError("Invalid query embedding")
        else:
            supabase = get_supabase()
        response = supabase.rpc(
            "match_vault_chunks",
            {
                "query_embedding": embedding,
                "match_threshold": match_threshold,
                "match_count": match_count,
                "vault_filter": vaults,
            },
        ).execute()
        if strict:
            if not isinstance(response.data, list) or len(response.data) > match_count:
                raise ValueError("Invalid vault response")
            chunks = [RagChunk.model_validate(row) for row in response.data]
            if any(not chunk.chunk_id.strip() or not chunk.source_key.strip()
                   or not chunk.chunk_text.strip() or not math.isfinite(chunk.similarity)
                   or not match_threshold < chunk.similarity <= 1 or chunk.vault not in vaults
                   for chunk in chunks):
                raise ValueError("Invalid vault evidence")
            return [chunk.model_dump() for chunk in chunks]
        return response.data or []
    except Exception as exc:
        logger.warning("match_vault_chunks RPC failed (%s)", type(exc).__name__)
        if strict:
            code = "vault_unavailable"
            if isinstance(exc, BackendSetupError):
                code = "vault_not_configured"
            elif getattr(exc, "code", None) in {
                "PGRST202", "PGRST204", "PGRST205", "42P01", "42703", "42883",
            }:
                code = "vault_setup_required"
            raise VaultSearchError(code) from exc
        return []


_SYSTEM_PROMPT = (
    "You are a CRISPR / base-editing research assistant for the CasAI Provenance Lab. "
    "Answer the user's question using ONLY the numbered context passages provided. "
    "Cite the passages you rely on inline using bracketed numbers like [1] or [2]. "
    "If the context does not contain enough information to answer, say so plainly "
    "instead of guessing. Keep the answer concise and grounded."
)


def _format_context(chunks: list[dict]) -> str:
    """Render retrieved chunks as a numbered, citable context block."""
    blocks = []
    for i, chunk in enumerate(chunks, start=1):
        label = (
            chunk.get("source_title")
            or chunk.get("source_path")
            or chunk.get("source_key")
            or "source"
        )
        text = (chunk.get("chunk_text") or "").strip()
        blocks.append(f"[{i}] {label}\n{text}")
    return "\n\n".join(blocks)


def generate_answer(query: str, chunks: list[dict], *, strict: bool = False) -> str | None:
    """
    Generate a grounded natural-language answer for *query* from retrieved *chunks*.

    Returns None when generation is unavailable (no API key) or when there is no
    context to ground on. Optional legacy callers retain null fallback; public
    strict calls distinguish generation failure from a successful empty search.
    """
    if not settings.openai_api_key:
        logger.warning("OPENAI_API_KEY not set — answer generation skipped")
        if strict:
            raise VaultSearchError("vault_not_configured")
        return None
    if not chunks:
        return None

    try:
        client = OpenAI(api_key=settings.openai_api_key)
        context = _format_context(chunks)
        response = client.chat.completions.create(
            model=settings.openai_chat_model,
            temperature=0.2,
            messages=[
                {"role": "system", "content": _SYSTEM_PROMPT},
                {
                    "role": "user",
                    "content": f"Question:\n{query}\n\nContext:\n{context}",
                },
            ],
        )
        answer = (response.choices[0].message.content or "").strip() or None
        if strict and answer is None:
            raise VaultSearchError("answer_generation_unavailable")
        return answer
    except VaultSearchError:
        raise
    except Exception as exc:
        logger.warning("answer generation failed (%s)", type(exc).__name__)
        if strict:
            raise VaultSearchError("answer_generation_unavailable") from exc
        return None


def answer_query(
    query: str,
    match_count: int = 3,
    match_threshold: float = settings.rag_match_threshold,
    vaults: list[str] | None = None,
    strict: bool = False,
) -> dict:
    """Retrieve context then generate a grounded answer. Returns answer + sources."""
    chunks = search_vault(
        query=query,
        match_count=match_count,
        match_threshold=match_threshold,
        vaults=vaults,
        strict=strict,
    )
    if not chunks:
        return {"answer": None, "sources": []}
    answer = (generate_answer(query, chunks, strict=True) if strict
              else generate_answer(query, chunks))
    return {"answer": answer, "sources": chunks}
