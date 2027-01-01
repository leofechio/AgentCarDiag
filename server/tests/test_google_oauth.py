"""
test_google_oauth.py — Testes do Proxy Confiável Docker/Cloudflare e Login com Conta Google (OAuth 2.0)
"""

from __future__ import annotations

from types import SimpleNamespace
from fastapi.testclient import TestClient

from app import config as app_config
from app.main import app
from app.routers import auth as auth_router
from app.security.honeypot_auth import get_client_ip, verify_session_token, SESSION_COOKIE_NAME


def test_docker_gateway_trusted_extracts_cloudflare_real_ip():
    req = SimpleNamespace(
        client=SimpleNamespace(host="172.18.0.1"),
        headers={"CF-Connecting-IP": "88.12.34.56"},
    )
    assert get_client_ip(req) == "88.12.34.56"


def test_google_oauth_full_flow_and_allowlist(monkeypatch):
    monkeypatch.setattr(app_config, "GOOGLE_OAUTH_CLIENT_ID", "test-client-id.apps.googleusercontent.com")
    monkeypatch.setattr(app_config, "GOOGLE_OAUTH_CLIENT_SECRET", "test-secret")
    monkeypatch.setattr(app_config, "GOOGLE_OAUTH_ALLOWED_EMAILS", ("leonardo@gmail.com",))

    client = TestClient(app)

    # 1. Config reports enabled
    r_cfg = client.get("/api/auth/google/config")
    assert r_cfg.status_code == 200
    assert r_cfg.json()["enabled"] is True

    # 2. Login redirects to Google with CSRF state cookie
    r_login = client.get("/api/auth/google/login", follow_redirects=False)
    assert r_login.status_code == 302
    assert "accounts.google.com/o/oauth2/v2/auth" in r_login.headers["location"]
    state = r_login.cookies.get("cardiag_oauth_state")
    assert state

    # 3. Callback rejects unauthorized email with 403
    monkeypatch.setattr(
        auth_router,
        "_exchange_google_code_for_userinfo",
        lambda code, uri: {"email": "intruso@gmail.com", "email_verified": True},
    )
    r_deny = client.get(f"/api/auth/google/callback?code=abc&state={state}", follow_redirects=False)
    assert r_deny.status_code == 403

    # 4. Callback accepts allowlisted verified Gmail and issues valid session cookie
    monkeypatch.setattr(
        auth_router,
        "_exchange_google_code_for_userinfo",
        lambda code, uri: {"email": "leonardo@gmail.com", "email_verified": True},
    )
    r_ok = client.get(f"/api/auth/google/callback?code=abc&state={state}", follow_redirects=False)
    assert r_ok.status_code == 302
    assert r_ok.headers["location"] == "/"
    sess_cookie = r_ok.cookies.get(SESSION_COOKIE_NAME)
    assert sess_cookie
    verified = verify_session_token(sess_cookie)
    assert verified is not None
    assert verified["username"] == "usuario1"
