"""Exercise the actual guarded rehearsal entry point in a separate process."""

import os
import subprocess
import sys
import textwrap
from pathlib import Path

import pytest

ROOT = Path(__file__).resolve().parents[3]
FIXTURE = ROOT / "test-fixtures/desktop-demo/rehearsal_server.py"


def environment():
    # Explicit synthetic settings override developer .env values without
    # inspecting or printing any real project URL, key or researcher record.
    return {
        **os.environ,
        "PYTHONDONTWRITEBYTECODE": "1",
        "ENVIRONMENT": "development",
        "VERCEL": "false",
        "LOCAL_DATABASE_DEMO": "false",
        "ACCESS_MODE": "accounts",
        "INTAKE_WORKSPACE_BACKEND": "supabase",
        "SUPABASE_URL": "https://fixture.invalid",
        "SUPABASE_SERVICE_KEY": "synthetic-fixture-only",
        "OPENAI_API_KEY": "synthetic-fixture-only",
        "CORS_ORIGIN": "http://localhost:3105",
    }


@pytest.mark.parametrize("mode", ["no_opt_in", "import"])
def test_fixture_requires_explicit_script_execution(mode):
    env = environment()
    env.pop("CASAI_DISPOSABLE_REHEARSAL", None)
    if mode == "import":
        env["CASAI_DISPOSABLE_REHEARSAL"] = "1"
    script = (
        "import runpy; runpy.run_path(" + repr(str(FIXTURE))
        + (", run_name='__main__')" if mode == "no_opt_in" else ")")
    )
    result = subprocess.run(
        [sys.executable, "-c", script], env=env, cwd=ROOT,
        capture_output=True, text=True, timeout=30,
    )
    assert result.returncode != 0
    assert "Test fixture only" in result.stderr


def test_supabase_environment_cannot_redirect_rehearsal_artifacts(tmp_path):
    env = environment()
    env["CASAI_DISPOSABLE_REHEARSAL"] = "1"
    env["TMPDIR"] = str(tmp_path)
    script = textwrap.dedent("""
        import runpy
        import socket
        from pathlib import Path
        from unittest.mock import patch

        import uvicorn

        seen = []

        def no_network(*args, **kwargs):
            raise AssertionError("The fixture test must never open an outbound socket")

        def serve(app, host, port):
            from fastapi.testclient import TestClient
            from app.api import dependencies
            from app.core.config import settings
            from app import db
            from app.modules.information_processor.workspace import LocalWorkspace

            assert host == "127.0.0.1" and port == 8815
            assert settings.access_mode == "demo"
            assert settings.intake_workspace_backend == "local"
            assert not settings.supabase_url
            assert not settings.supabase_service_key
            assert not settings.openai_api_key
            seen.append(settings.intake_workspace_root)
            assert settings.intake_workspace_root.is_dir()
            assert isinstance(dependencies.get_intake_workspace(), LocalWorkspace)
            for factory in (dependencies.create_client, db.create_client):
                try:
                    factory("https://fixture.invalid", "synthetic-fixture-only")
                except RuntimeError as error:
                    assert "Hosted clients are disabled" in str(error)
                else:
                    raise AssertionError("Hosted client construction was not blocked")

            with TestClient(app) as client:
                marker = client.get("/__disposable_rehearsal__").json()
                assert marker == {"disposable": True, "hosted_writes": False}
                response = client.post("/api/v1/intake/research-drafts", json={
                    "input_method": "fasta", "molecule_type": "DNA",
                    "content": ">synthetic_isolation\\nACGTACGT\\n",
                })
                assert response.status_code == 201
                draft = response.json()
                reopened = client.get("/api/v1/intake/research-drafts/" + draft["draft_id"])
                assert reopened.status_code == 200
                assert reopened.json()["draft"] == draft["draft"]
                assert any(settings.intake_workspace_root.rglob("*"))

        with (
            patch.object(uvicorn, "run", serve),
            patch.object(socket.socket, "connect", no_network),
        ):
            runpy.run_path(FIXTURE_PATH, run_name="__main__")
        assert len(seen) == 1 and not Path(seen[0]).exists()
    """)
    result = subprocess.run(
        [sys.executable, "-c", "FIXTURE_PATH = " + repr(str(FIXTURE)) + "\n" + script],
        env=env, cwd=ROOT, capture_output=True, text=True, timeout=45,
    )
    assert result.returncode == 0, result.stderr
