import uuid
import pytest
from fastapi.testclient import TestClient
from backend.app.main import app
from backend.app.config import get_database_url, settings
from backend.app.auth import create_access_token, COOKIE_NAME

def test_get_index():
    with TestClient(app) as client:
        # Pass auth cookie
        token = create_access_token({"sub": "admin", "is_admin": True})
        client.cookies.set(COOKIE_NAME, token)
        response = client.get("/")
        assert response.status_code == 200
        assert "HONEYBADGER" in response.text
        assert "Fleet & Patch Engine" in response.text or "Patch" in response.text

def test_get_installers():
    with TestClient(app) as client:
        sh_resp = client.get("/install.sh")
        assert sh_resp.status_code == 200
        assert "systemd" in sh_resp.text

        ps_resp = client.get("/install.ps1")
        assert ps_resp.status_code == 200
        assert "Honeybadger" in ps_resp.text

        uninst_resp = client.get("/uninstall.ps1")
        assert uninst_resp.status_code == 200
        assert "Honeybadger" in uninst_resp.text

        rel_resp = client.get("/releases/latest")
        assert rel_resp.status_code == 200
        data = rel_resp.json()
        assert "windows_tray" in data
        assert "windows_icon" in data

def test_create_and_delete_host():
    with TestClient(app) as client:
        test_id = f"pc-test-{uuid.uuid4().hex[:6]}"
        create_payload = {
            "id": test_id,
            "hostname": "DESKTOP-TEST",
            "os_type": "windows",
            "ip_address": "192.168.10.99"
        }

        # 1. Without auth -> Must return 401 Unauthorized
        res_unauth = client.post("/api/hosts", json=create_payload)
        assert res_unauth.status_code == 401

        # 2. Authenticate as admin
        token = create_access_token({"sub": "admin", "is_admin": True})
        client.cookies.set(COOKIE_NAME, token)

        # Create a new host
        res_create = client.post("/api/hosts", json=create_payload)
        assert res_create.status_code == 200
        assert res_create.json()["status"] == "ok"

        # Verify host is in host list
        hosts_res = client.get("/api/hosts")
        assert hosts_res.status_code == 200
        hosts = hosts_res.json()
        assert any(h["id"] == test_id for h in hosts)

        # Duplicate creation should fail
        dup_res = client.post("/api/hosts", json=create_payload)
        assert dup_res.status_code == 400

        # Delete the host
        del_res = client.delete(f"/api/hosts/{test_id}")
        assert del_res.status_code == 200
        assert del_res.json()["status"] == "ok"

        # Verify host is gone
        hosts_res_after = client.get("/api/hosts")
        assert not any(h["id"] == test_id for h in hosts_res_after.json())

        # Deleting non-existent host should return 404
        del_404 = client.delete("/api/hosts/non-existent-pc")
        assert del_404.status_code == 404

def test_postgres_url_normalization(monkeypatch):
    # Test standard postgresql:// URL conversion to postgresql+asyncpg://
    monkeypatch.setenv("HONEYBADGER_DB_URL", "postgresql://admin:secret@pgserver:5432/honeybadger_db")
    url = get_database_url()
    assert url == "postgresql+asyncpg://admin:secret@pgserver:5432/honeybadger_db"

    # Test postgres:// prefix
    monkeypatch.setenv("HONEYBADGER_DB_URL", "postgres://admin:secret@pgserver:5432/honeybadger_db")
    url_short = get_database_url()
    assert url_short == "postgresql+asyncpg://admin:secret@pgserver:5432/honeybadger_db"

    # Test individual variables
    monkeypatch.delenv("HONEYBADGER_DB_URL", raising=False)
    monkeypatch.setenv("POSTGRES_DB", "mydb")
    monkeypatch.setenv("POSTGRES_USER", "myuser")
    monkeypatch.setenv("POSTGRES_PASSWORD", "mypass")
    monkeypatch.setenv("POSTGRES_HOST", "db.internal")
    monkeypatch.setenv("POSTGRES_PORT", "5433")
    url_env = get_database_url()
    assert url_env == "postgresql+asyncpg://myuser:mypass@db.internal:5433/mydb"
