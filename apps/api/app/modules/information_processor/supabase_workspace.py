"""Private immutable object storage; no local cache, public URLs or overwrite fallback."""

import re
from uuid import UUID

from storage3.exceptions import StorageApiError

from app.modules.information_processor.workspace import (
    DraftNotFoundError,
    LocalWorkspace,
    WorkspaceIntegrityError,
    WorkspaceUnavailableError,
)

MAX_OBJECT_BYTES = 32_000_000
_COLLECTIONS = {
    "artifacts", "drafts", "versions", "guide-maps", "guide-rankings",
    "scene-manifests", "simulation-plans",
}


def validate_bucket(bucket: str) -> str:
    if not re.fullmatch(r"[a-z0-9][a-z0-9-]{1,61}[a-z0-9]", bucket, flags=re.ASCII):
        raise ValueError("Workspace bucket must be a lowercase bucket identifier")
    return bucket


def validate_namespace(namespace: str) -> str:
    if namespace == "demo":
        return namespace
    if namespace.startswith("users/"):
        identity = namespace.removeprefix("users/")
        try:
            if str(UUID(identity)) == identity:
                return namespace
        except ValueError:
            pass
    raise WorkspaceIntegrityError("Workspace namespace must be demo or a canonical user UUID")


class SupabaseWorkspace(LocalWorkspace):
    """Reuse workspace contracts with remote I/O only; never initialize filesystem paths.

    Scope is selected by the server dependency, not from a request path. The
    server credential must remain private and the bucket must not be public.
    """

    def __init__(self, storage, bucket: str, namespace: str) -> None:
        self.bucket = validate_bucket(bucket)
        self.namespace = validate_namespace(namespace)
        try:
            metadata = storage.get_bucket(self.bucket)
        except Exception as exc:
            raise WorkspaceUnavailableError("Private processor storage unavailable") from exc
        if metadata.public is not False or metadata.id != self.bucket:
            raise WorkspaceUnavailableError("Processor storage requires a matching private bucket")
        self.objects = storage.from_(self.bucket)

    def _key(self, collection: str, identity: str) -> str:
        if collection not in _COLLECTIONS:
            raise WorkspaceIntegrityError("Unknown workspace collection")
        digest = self._hex(identity)
        suffix = f"sha256/{digest[:2]}/{digest}" if collection == "artifacts" else f"{digest}.json"
        return f"{self.namespace}/{collection}/{suffix}"

    def _read_record(
        self, collection: str, identity: str, label: str, max_bytes: int | None = None,
    ) -> bytes:
        key = self._key(collection, identity)
        try:
            content = self.objects.download(key)
        except StorageApiError as exc:
            missing = exc.code == "NoSuchKey" or (
                exc.code == "not_found" and exc.message == "Object not found"
            )
            if missing:
                raise DraftNotFoundError(f"{label} does not exist in this workspace") from None
            raise WorkspaceUnavailableError("Processor object could not be read") from exc
        except Exception as exc:
            raise WorkspaceUnavailableError("Processor storage unavailable") from exc
        limit = min(MAX_OBJECT_BYTES, max_bytes) if max_bytes is not None else MAX_OBJECT_BYTES
        if not isinstance(content, bytes) or len(content) > limit:
            raise WorkspaceIntegrityError("Processor object exceeds its byte budget or is invalid")
        return content

    def _write_record(self, collection: str, identity: str, content: bytes) -> None:
        key = self._key(collection, identity)
        if not isinstance(content, bytes) or len(content) > MAX_OBJECT_BYTES:
            raise WorkspaceIntegrityError("Processor object exceeds its byte budget or is invalid")
        try:
            self.objects.upload(key, content, file_options={
                "content-type": "application/octet-stream", "upsert": "false",
                "cache-control": "0",
            })
        except StorageApiError as exc:
            # Only a known object collision may reopen a winner. Never treat a
            # timeout, permission error or quota failure as a successful write.
            if exc.code not in {"ResourceAlreadyExists", "KeyAlreadyExists", "Duplicate"}:
                raise WorkspaceUnavailableError("Processor object could not be saved") from exc
        except Exception as exc:
            raise WorkspaceUnavailableError("Processor storage unavailable") from exc
        try:
            stored = self._read_record(collection, identity, "Processor object")
        except DraftNotFoundError as exc:
            raise WorkspaceUnavailableError("Processor write could not be verified") from exc
        if stored != content:
            raise WorkspaceIntegrityError("Immutable workspace object has conflicting bytes")
