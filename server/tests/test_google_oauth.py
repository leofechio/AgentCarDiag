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


def test_adversarial_external_api_write_guard_3_variants():
    """
    Padrão Google Mantis — testa o middleware global api_write_auth_guard com
    3 variantes adversariais simulando atacante externo via Cloudflare Tunnel:
      1. Sem cookie / sem header Authorization
      2. Cookie cardiag_session forjado (assinatura HMAC inválida)
      3. Header Authorization: Bearer inválido
    E confirma que um usuário autenticado com sessão assinada passa normalmente.
    """
    from app.security.honeypot_auth import create_session_token

    client = TestClient(app, client=("172.18.0.1", 54321))
    ext_headers = {"CF-Connecting-IP": "203.0.113.99"}

    targets = [
        ("/api/training/sessions", {"case_id": "CASE_001"}),
        ("/api/fleet/teltonika/fmc650/ingest-io", {"io_elements": {"10455": 80}}),
    ]

    for url, body in targets:
        # Variante 1: sem credenciais
        r1 = client.post(url, json=body, headers=ext_headers)
        assert r1.status_code == 401, f"Variante 1 falhou em {url}: {r1.status_code}"

        # Variante 2: cookie forjado
        r2 = client.post(
            url,
            json=body,
            headers={**ext_headers, "Cookie": f"{SESSION_COOKIE_NAME}=usuario1:pasta_usuario1:9999999999:deadbeef"},
        )
        assert r2.status_code == 401, f"Variante 2 falhou em {url}: {r2.status_code}"

        # Variante 3: Bearer token falso
        r3 = client.post(
            url,
            json=body,
            headers={**ext_headers, "Authorization": "Bearer fake_forged_token_123"},
        )
        assert r3.status_code == 401, f"Variante 3 falhou em {url}: {r3.status_code}"

    # Controle positivo: sessão assinada real é aceita
    valid_token = create_session_token("usuario1", "pasta_usuario1")
    r_ok = client.post(
        "/api/training/sessions",
        json={"case_id": "CASE_001"},
        headers={**ext_headers, "Authorization": f"Bearer {valid_token}"},
    )
    assert r_ok.status_code == 200

    # Rotas GET sensíveis também bloqueadas externamente sem sessão
    for get_url in ("/api/remote/transcript", "/api/training/dashboard", "/api/manuals"):
        rg_deny = client.get(get_url, headers=ext_headers)
        assert rg_deny.status_code == 401, f"GET externo vazando em {get_url}: {rg_deny.status_code}"
        rg_ok = client.get(get_url, headers={**ext_headers, "Authorization": f"Bearer {valid_token}"})
        assert rg_ok.status_code == 200
