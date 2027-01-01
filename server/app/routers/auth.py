"""
auth.py — Router de Autenticação Multi-Box Honeypot Defense
AgentCarDiag Security Subsystem
"""

import json
import logging
import secrets
import urllib.parse
import urllib.request
from typing import List, Optional
from pydantic import BaseModel, Field
from fastapi import APIRouter, Request, Response, HTTPException, status, Depends
from fastapi.responses import RedirectResponse

from app import config as app_config
from app.security.honeypot_auth import (
    get_client_ip,
    check_ip_blocked,
    validate_multi_box_credentials,
    create_session_token,
    SESSION_COOKIE_NAME,
    verify_session_token,
    unblock_ip_manual,
    get_all_blocked_ips,
    load_users_config
)
from app.dependencies import verify_admin_only

logger = logging.getLogger("cardiag.routers.auth")
router = APIRouter(prefix="/api/auth", tags=["Honeypot Authentication"])


class MultiBoxLoginPayload(BaseModel):
    boxes: List[str] = Field(
        ...,
        description="Array exato de 5 posições de caixas para o Multi-Box Honeypot Defense.",
        min_length=5,
        max_length=5
    )


class UnblockIPPayload(BaseModel):
    ip: str = Field(..., description="Endereço IP para desbloqueio manual.")


@router.post("/login")
async def login_multi_box(
    payload: MultiBoxLoginPayload,
    request: Request,
    response: Response
):
    """
    Processa a submissão assíncrona das 5 caixas de entrada.
    Aplica Honeypot Trap, Brute-Force Lockout e autenticação dinâmica.
    """
    client_ip = get_client_ip(request)

    # 1. Verifica se o IP do cliente já está bloqueado
    is_blocked, block_details = await check_ip_blocked(client_ip)
    if is_blocked and block_details:
        rem_sec = block_details.get("remaining_seconds", 0)
        rem_min = max(1, rem_sec // 60)
        raise HTTPException(
            status_code=status.HTTP_403_FORBIDDEN,
            detail=f"Seu endereço IP ({client_ip}) está bloqueado. Tempo restante: {rem_min} minuto(s). Motivo: {block_details.get('reason')}"
        )

    # 2. Executa a validação das 5 caixas
    result = await validate_multi_box_credentials(payload.boxes, client_ip)

    # 3. Define Cookie HTTPOnly de Sessão
    response.set_cookie(
        key=SESSION_COOKIE_NAME,
        value=result["session_token"],
        httponly=True,
        samesite="lax",
        secure=False,  # Permite HTTP em rede local da oficina / HTTPS em produção
        max_age=86400  # 24 horas
    )

    return {
        "status": "ok",
        "user": result["username"],
        "folder": result["folder"],
        "token": result["session_token"],
        "redirect": "/",
        "message": "Autenticação realizada com sucesso."
    }


@router.get("/status")
async def get_auth_status(request: Request):
    """
    Retorna o status atual da sessão e do IP do requisitante.
    """
    client_ip = get_client_ip(request)
    is_blocked, block_details = await check_ip_blocked(client_ip)

    # Verifica token via Cookie ou Header Authorization
    token = request.cookies.get(SESSION_COOKIE_NAME)
    if not token:
        auth_header = request.headers.get("Authorization", "")
        if auth_header.startswith("Bearer "):
            token = auth_header.replace("Bearer ", "").strip()

    session_data = verify_session_token(token) if token else None

    return {
        "client_ip": client_ip,
        "is_blocked": is_blocked,
        "block_details": block_details,
        "authenticated": session_data is not None,
        "user": session_data.get("username") if session_data else None,
        "folder": session_data.get("folder") if session_data else None
    }


@router.post("/logout")
async def logout(response: Response):
    """Encerra a sessão e expira o cookie de autenticação."""
    response.delete_cookie(key=SESSION_COOKIE_NAME)
    return {"status": "ok", "message": "Sessão encerrada com sucesso."}


@router.get("/blocked-ips")
async def list_blocked_ips_endpoint(admin_data: dict = Depends(verify_admin_only)):
    """Lista todos os IPs bloqueados (Restrito ao Administrador)."""
    blocked_list = await get_all_blocked_ips()
    return {"total": len(blocked_list), "blocked_ips": blocked_list}


@router.post("/unblock-ip")
async def unblock_ip_endpoint(
    payload: UnblockIPPayload,
    admin_data: dict = Depends(verify_admin_only)
):
    """Desbloqueia manualmente um IP (Restrito ao Administrador)."""
    success = await unblock_ip_manual(payload.ip)
    if success:
        return {"status": "ok", "message": f"IP {payload.ip} desbloqueado com sucesso."}
    raise HTTPException(
        status_code=status.HTTP_400_BAD_REQUEST,
        detail=f"Não foi possível desbloquear o IP {payload.ip}."
    )


# ─── Google OAuth 2.0 (Entrar com Conta Google) ───────────────────────────────

OAUTH_STATE_COOKIE = "cardiag_oauth_state"


def _google_oauth_enabled() -> bool:
    return bool(
        app_config.GOOGLE_OAUTH_CLIENT_ID
        and app_config.GOOGLE_OAUTH_CLIENT_SECRET
        and app_config.GOOGLE_OAUTH_ALLOWED_EMAILS
    )


def _exchange_google_code_for_userinfo(code: str, redirect_uri: str) -> dict:
    token_data = urllib.parse.urlencode({
        "code": code,
        "client_id": app_config.GOOGLE_OAUTH_CLIENT_ID,
        "client_secret": app_config.GOOGLE_OAUTH_CLIENT_SECRET,
        "redirect_uri": redirect_uri,
        "grant_type": "authorization_code",
    }).encode("utf-8")
    req = urllib.request.Request(
        "https://oauth2.googleapis.com/token",
        data=token_data,
        headers={"Content-Type": "application/x-www-form-urlencoded"},
        method="POST",
    )
    with urllib.request.urlopen(req, timeout=15) as resp:
        tokens = json.loads(resp.read().decode("utf-8"))
    access_token = tokens.get("access_token")
    if not access_token:
        raise ValueError("Google OAuth não retornou access_token.")

    info_req = urllib.request.Request(
        "https://www.googleapis.com/oauth2/v3/userinfo",
        headers={"Authorization": f"Bearer {access_token}"},
    )
    with urllib.request.urlopen(info_req, timeout=15) as resp:
        return json.loads(resp.read().decode("utf-8"))


@router.get("/google/config")
async def google_oauth_config():
    """Indica se o Login com Conta Google está configurado no servidor."""
    return {
        "enabled": _google_oauth_enabled(),
        "login_url": "/api/auth/google/login",
    }


@router.get("/google/login")
async def google_oauth_login():
    """Inicia fluxo OAuth 2.0 com Google (protegido por cookie de state CSRF)."""
    if not _google_oauth_enabled():
        raise HTTPException(
            status_code=status.HTTP_503_SERVICE_UNAVAILABLE,
            detail="Login com Google ainda não configurado no .env do servidor (GOOGLE_OAUTH_CLIENT_ID/SECRET/ALLOWED_EMAILS).",
        )
    state = secrets.token_urlsafe(24)
    params = urllib.parse.urlencode({
        "client_id": app_config.GOOGLE_OAUTH_CLIENT_ID,
        "redirect_uri": app_config.GOOGLE_OAUTH_REDIRECT_URI,
        "response_type": "code",
        "scope": "openid email profile",
        "state": state,
        "prompt": "select_account",
    })
    redirect = RedirectResponse(url=f"https://accounts.google.com/o/oauth2/v2/auth?{params}", status_code=302)
    redirect.set_cookie(
        key=OAUTH_STATE_COOKIE,
        value=state,
        httponly=True,
        samesite="lax",
        secure=False,
        max_age=600,
    )
    return redirect


@router.get("/google/callback")
async def google_oauth_callback(request: Request, code: str = "", state: str = ""):
    """Valida retorno do Google OAuth, confere e-mail na allowlist e emite sessão assinada."""
    if not _google_oauth_enabled():
        raise HTTPException(status_code=503, detail="Google OAuth não configurado.")
    saved_state = request.cookies.get(OAUTH_STATE_COOKIE, "")
    if not code or not state or not saved_state or not secrets.compare_digest(state, saved_state):
        raise HTTPException(status_code=400, detail="Estado OAuth inválido ou expirado.")

    try:
        userinfo = _exchange_google_code_for_userinfo(code, app_config.GOOGLE_OAUTH_REDIRECT_URI)
    except Exception as exc:
        logger.error(f"[GoogleOAuth] Falha ao trocar código: {exc}")
        raise HTTPException(status_code=502, detail="Falha ao validar login com o Google.") from exc

    email = str(userinfo.get("email", "")).strip().lower()
    verified = bool(userinfo.get("email_verified", False))
    if not verified or email not in app_config.GOOGLE_OAUTH_ALLOWED_EMAILS:
        logger.warning(f"[GoogleOAuth] Acesso negado para e-mail não autorizado: {email}")
        raise HTTPException(status_code=403, detail="Conta Google não autorizada para acessar este servidor.")

    session_token = create_session_token(username="usuario1", folder="pasta_usuario1")
    redirect = RedirectResponse(url="/", status_code=302)
    redirect.delete_cookie(key=OAUTH_STATE_COOKIE)
    redirect.set_cookie(
        key=SESSION_COOKIE_NAME,
        value=session_token,
        httponly=True,
        samesite="lax",
        secure=False,
        max_age=86400 * 7,  # 7 dias
    )
    return redirect
