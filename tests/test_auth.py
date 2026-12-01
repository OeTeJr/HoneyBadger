import pytest
from fastapi.testclient import TestClient
from backend.app.main import app
from backend.app.auth import hash_password, verify_password, create_access_token, decode_access_token, COOKIE_NAME
from backend.app.config import settings

def test_password_hashing():
    pw = "SuperSecret123!"
    hashed = hash_password(pw)
    assert hashed != pw
    assert verify_password(pw, hashed) is True
    assert verify_password("WrongPassword", hashed) is False

def test_jwt_token_handling():
    payload = {"sub": "testuser", "user_id": 42, "is_admin": True}
    token = create_access_token(payload)
    decoded = decode_access_token(token)
    assert decoded is not None
    assert decoded["sub"] == "testuser"
    assert decoded["user_id"] == 42
    assert decoded["is_admin"] is True

    # Invalid token
    assert decode_access_token("invalid.token.payload") is None

def test_login_and_logout_flow():
    with TestClient(app) as client:
        # 1. Unauthenticated request to / should redirect to /login
        resp_unauth = client.get("/", follow_redirects=False)
        assert resp_unauth.status_code == 302
        assert "/login" in resp_unauth.headers["location"]

        # 2. Get login page
        resp_login_page = client.get("/login")
        assert resp_login_page.status_code == 200
        assert "HONEYBADGER" in resp_login_page.text

        # 3. Wrong credentials
        resp_bad_login = client.post("/auth/login", data={"username": "admin", "password": "wrongpassword"})
        assert resp_bad_login.status_code == 401

        # 4. Correct credentials (default admin/admin)
        resp_good_login = client.post(
            "/auth/login",
            data={"username": settings.initial_admin_username, "password": settings.initial_admin_password},
            follow_redirects=False
        )
        assert resp_good_login.status_code == 302
        assert COOKIE_NAME in resp_good_login.cookies

        # 5. Access dashboard with session cookie
        client.cookies.set(COOKIE_NAME, resp_good_login.cookies[COOKIE_NAME])
        resp_dashboard = client.get("/")
        assert resp_dashboard.status_code == 200
        assert "HONEYBADGER" in resp_dashboard.text

        # 6. Check /auth/me
        resp_me = client.get("/auth/me")
        assert resp_me.status_code == 200
        assert resp_me.json()["username"] == settings.initial_admin_username

        # 7. Logout
        resp_logout = client.get("/auth/logout", follow_redirects=False)
        assert resp_logout.status_code == 302
        assert "/login" in resp_logout.headers["location"]

def test_authentik_sso_redirect(monkeypatch):
    with TestClient(app) as client:
        # Temporarily enable Authentik
        monkeypatch.setattr(settings, "authentik_enabled", True)
        monkeypatch.setattr(settings, "authentik_base_url", "https://authentik.test.company")
        monkeypatch.setattr(settings, "authentik_client_id", "hb-client-123")

        sso_resp = client.get("/auth/sso/login", follow_redirects=False)
        assert sso_resp.status_code == 302
        assert "https://authentik.test.company/application/o/authorize/" in sso_resp.headers["location"]
        assert "client_id=hb-client-123" in sso_resp.headers["location"]
