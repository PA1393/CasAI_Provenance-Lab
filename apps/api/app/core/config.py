from __future__ import annotations

from pathlib import Path
from typing import Literal
from urllib.parse import urlsplit

from pydantic import field_validator, model_validator
from pydantic_settings import BaseSettings, SettingsConfigDict

# Resolve the .env at apps/api/.env regardless of the process working directory
# (config.py lives at apps/api/app/core/config.py, so go up three parents).
_ENV_FILE = Path(__file__).resolve().parents[2] / ".env"


class Settings(BaseSettings):
    app_name: str = "CasAI Provenance Lab API"
    environment: Literal["development", "test", "production"] = "development"
    api_prefix: str = "/api/v1"
    # Demo is deliberately a separate, non-private data namespace. Accounts are deferred.
    access_mode: Literal["demo", "accounts"] = "demo"
    cors_origin: str = "http://localhost:3000"
    max_request_bytes: int = 12_000_000
    rate_limit_requests_per_minute: int = 0
    rate_limit_max_clients: int = 10_000
    supabase_url: str = ""
    supabase_service_key: str = ""
    # Explicit local recovery profile; never inferred from a hostname alone.
    local_database_demo: bool = False
    openai_api_key: str = ""
    openai_chat_model: str = "gpt-4o-mini"
    # RAG retrieval similarity floor — single source of truth for the default.
    # Measured against the live vault: relevant crop/technique/regulator queries
    # score ~0.55-0.73, off-topic queries top out ~0.17, so 0.25 drops noise
    # without trimming real matches. A tuned starting point; override with
    # RAG_MATCH_THRESHOLD in .env.
    rag_match_threshold: float = 0.25
    # Vault(s) queried when a prompt doesn't specify one. Demo scope is crop-only;
    # override with DEFAULT_VAULT in .env once more vaults exist.
    default_vault: str = "crop"
    scientific_tool_timeout_seconds: int = 900
    crispor_command: str = "crispor.py"
    crispor_genome_dir: str = ""
    cas_offinder_command: str = "cas-offinder"
    cas_offinder_device: str = "C"
    crispresso_command: str = "CRISPResso"
    indelphi_python: str = "python"
    indelphi_model_dir: str = ""
    intake_workspace_root: Path = _ENV_FILE.parent / ".casai-workspace"
    intake_workspace_backend: Literal["local", "supabase"] = "local"
    intake_workspace_bucket: str = "casai-processor"
    vercel: bool = False

    @field_validator("intake_workspace_bucket")
    @classmethod
    def validate_workspace_bucket(cls, value: str) -> str:
        from app.modules.information_processor.supabase_workspace import validate_bucket
        return validate_bucket(value)

    @field_validator("cors_origin")
    @classmethod
    def validate_cors_origin(cls, value: str) -> str:
        origin = value.rstrip("/")
        if origin == "*" or not origin.startswith(("http://", "https://")):
            raise ValueError("CORS_ORIGIN must be one explicit HTTP(S) origin")
        if "," in origin or " " in origin:
            raise ValueError("CORS_ORIGIN must contain exactly one origin")
        return origin

    @field_validator("max_request_bytes")
    @classmethod
    def validate_request_limit(cls, value: int) -> int:
        if not 1_000_000 <= value <= 100_000_000:
            raise ValueError("MAX_REQUEST_BYTES must be between 1 MB and 100 MB")
        return value

    @field_validator("rate_limit_requests_per_minute")
    @classmethod
    def validate_rate_limit(cls, value: int) -> int:
        if not 0 <= value <= 100_000:
            raise ValueError("RATE_LIMIT_REQUESTS_PER_MINUTE must be between 0 and 100000")
        return value

    @field_validator("rate_limit_max_clients")
    @classmethod
    def validate_rate_limit_clients(cls, value: int) -> int:
        if not 100 <= value <= 1_000_000:
            raise ValueError("RATE_LIMIT_MAX_CLIENTS must be between 100 and 1000000")
        return value

    @model_validator(mode="after")
    def validate_production_transport(self) -> Settings:
        if self.vercel and self.intake_workspace_backend != "supabase":
            raise ValueError("Vercel requires durable Supabase processor storage")
        if self.intake_workspace_backend == "supabase":
            address = urlsplit(self.supabase_url)
            if (self.local_database_demo or not self.supabase_service_key
                    or address.scheme != "https" or not address.hostname
                    or address.username or address.password or address.query or address.fragment
                    or address.path not in {"", "/"}):
                raise ValueError("Supabase workspace requires a server key and HTTPS project URL")
        if self.local_database_demo:
            address = urlsplit(self.supabase_url)
            if (self.environment != "development" or self.access_mode != "demo"
                    or address.scheme != "http"
                    or address.hostname not in {"127.0.0.1", "localhost", "::1"}
                    or address.username or address.password or address.query or address.fragment
                    or address.path not in {"", "/"}):
                raise ValueError(
                    "Local database demo requires development demo mode "
                    "and a loopback HTTP API origin"
                )
        if self.environment == "production" and not self.cors_origin.startswith("https://"):
            raise ValueError("Production CORS_ORIGIN must use HTTPS")
        if self.environment == "production" and self.rate_limit_requests_per_minute == 0:
            raise ValueError("Production requires a nonzero rate limit")
        return self

    model_config = SettingsConfigDict(
        env_file=_ENV_FILE,
        env_file_encoding="utf-8",
        extra="ignore",
    )


settings = Settings()
