import hashlib
import sqlite3
from urllib.parse import parse_qs, urlparse

from fastapi.testclient import TestClient

import app as dashboard_module
import main as procureai_main
import procureai_store as shared_store


def _isolated_auth_app(tmp_path, monkeypatch):
    database = tmp_path / "procureai-google-auth.db"
    monkeypatch.setenv("PROCUREAI_DB_PATH", str(database))
    monkeypatch.setenv("PROCUREAI_BACKUP_DIR", str(tmp_path / "backups"))
    monkeypatch.setenv("PROCUREAI_AUTO_BACKUP", "false")
    monkeypatch.setenv("FRONTEND_URL", "https://testserver")
    monkeypatch.setenv("PROCUREAI_GOOGLE_CLIENT_ID", "procureai-client-id")
    monkeypatch.setenv("PROCUREAI_GOOGLE_CLIENT_SECRET", "test-only-secret")
    monkeypatch.setenv("PROCUREAI_PUBLIC_URL", "https://testserver")
    monkeypatch.setattr(dashboard_module, "DB", database)
    monkeypatch.setattr(shared_store, "DB_PATH", database)
    monkeypatch.setattr(procureai_main.intake_store, "path", str(database))
    return database


def test_google_signup_start_uses_separate_oauth_config_and_pkce(tmp_path, monkeypatch):
    database = _isolated_auth_app(tmp_path, monkeypatch)
    with TestClient(procureai_main.app, base_url="https://testserver") as client:
        response = client.post("/api/auth/google/start", json={
            "intent": "register",
            "company_name": "Example Industrial Services",
            "full_name": "Test User",
            "email": "test@example.com",
            "currency": "NGN",
        })
        assert response.status_code == 200, response.text
        assert client.cookies.get("procureai_google_state")
        authorization = response.json()["authorization_url"]
        query = parse_qs(urlparse(authorization).query)
        assert urlparse(authorization).netloc == "accounts.google.com"
        assert query["client_id"] == ["procureai-client-id"]
        assert query["redirect_uri"] == ["https://testserver/api/auth/google/callback"]
        assert query["scope"] == ["openid email profile"]
        assert query["code_challenge_method"] == ["S256"]
        assert query["state"] and query["nonce"] and query["code_challenge"]
        with sqlite3.connect(database) as db:
            state_table = db.execute(
                "SELECT name FROM sqlite_master WHERE type='table' AND name='procureai_google_oauth_states'"
            ).fetchone()
        assert state_table is not None


def test_google_signup_start_rejects_missing_company_and_untrusted_origin(tmp_path, monkeypatch):
    _isolated_auth_app(tmp_path, monkeypatch)
    with TestClient(procureai_main.app, base_url="https://testserver") as client:
        missing_company = client.post("/api/auth/google/start", json={"intent": "register"})
        assert missing_company.status_code == 422
        untrusted = client.post(
            "/api/auth/google/start",
            headers={"Origin": "https://attacker.example"},
            json={"intent": "signin"},
        )
        assert untrusted.status_code == 403


def test_google_callback_is_public_but_rejects_missing_state():
    with TestClient(procureai_main.app, base_url="https://testserver") as client:
        response = client.get("/api/auth/google/callback?code=bad", follow_redirects=False)
        assert response.status_code == 302
        assert "google_error=" in response.headers["location"]
