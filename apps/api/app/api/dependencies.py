"""Shared FastAPI dependencies for local demo services."""

from typing import Literal

from supabase import ClientOptions, create_client

from app.core.auth import current_identity
from app.core.config import settings
from app.modules.information_processor.workspace import LocalWorkspace, WorkspaceUnavailableError


def get_storage_backend() -> Literal["supabase", "local_postgres", "temporary"]:
    """Describe the configured adapter, not its health or persistence guarantee."""
    return "local_postgres" if settings.local_database_demo else "supabase"


def get_intake_workspace() -> LocalWorkspace:
    """Construct the configured workspace; dependency overrides isolate tests."""

    identity = current_identity.get()
    if settings.intake_workspace_backend == "supabase":
        from app.modules.information_processor.supabase_workspace import SupabaseWorkspace

        if settings.access_mode == "demo":
            namespace = "demo"
        elif identity is not None:
            namespace = f"users/{identity.user_id}"
        else:
            raise WorkspaceUnavailableError("An authenticated workspace identity is required")
        try:
            client = create_client(settings.supabase_url, settings.supabase_service_key,
                                   options=ClientOptions(storage_client_timeout=20,
                                                         persist_session=False,
                                                         auto_refresh_token=False))
            return SupabaseWorkspace(client.storage, settings.intake_workspace_bucket, namespace)
        except WorkspaceUnavailableError:
            raise
        except Exception as exc:
            raise WorkspaceUnavailableError("Processor storage setup unavailable") from exc
    root = settings.intake_workspace_root
    if settings.access_mode == "demo":
        root = root / "demo"
    elif identity is not None:
        root = root / "users" / identity.user_id
    return LocalWorkspace(root)
