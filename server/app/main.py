"""
main.py — Ponto de Entrada da Aplicação AgentCarDiag
Arquitetura Modularizada (FastAPI + WebSockets + SQLite + AI)
"""

import base64
import ipaddress
import logging
import secrets
from contextlib import asynccontextmanager
from fastapi import FastAPI, Request
from fastapi.responses import JSONResponse
from fastapi.staticfiles import StaticFiles

from app.config import ADMIN_PASSWORD, ADMIN_USER, STATIC_DIR, SYSTEM_VERSION
from app.security.honeypot_auth import SESSION_COOKIE_NAME, get_client_ip, verify_session_token
from app import database as db
from app.websocket_manager import gateway_manager
from app.homesim.database import init_db as init_homesim_db
from app.homesim.main import homesim_app

# Routers Modulares
from app.routers.views import router as views_router
from app.routers.system import router as system_router
from app.routers.websockets import router as websockets_router
from app.routers.sessions import router as sessions_router
from app.routers.dev_agent import create_dev_agent_router
from app.routers.fleet import router as fleet_router
from app.routers.devices import router as devices_router
from app.routers.reports import router as reports_router
from app.routers.antigravity_bridge import router as remote_bridge_router
from app.routers.ota import router as ota_router
from app.routers.diagnosis import router as diagnosis_router
from app.routers.flasher import router as flasher_router
from app.routers.xpro_diag import router as xpro_diag_router
from app.routers.auth import router as auth_router
from app.routers.platform import router as platform_router
from app.routers.vlinker_bridge import router as vlinker_bridge_router
from app.routers.training import router as training_router
from app.routers.teltonika import router as teltonika_router
from app.core.evidence_engine import evidence_engine
from app.core.flight_recorder import flight_recorder
from app.core.teltonika_tcp_server import teltonika_tcp_server

# ─── Configuração de Logging ──────────────────────────────────────────────────

logging.basicConfig(
    level=logging.INFO,
    format="%(asctime)s [%(levelname)s] %(name)s — %(message)s",
    datefmt="%H:%M:%S",
)
logger = logging.getLogger("cardiag.main")


# ─── Ciclo de Vida da Aplicação (Lifespan) ────────────────────────────────────

@asynccontextmanager
async def lifespan(app: FastAPI):
    # Inicializa banco de dados SQLite na inicialização
    await db.init_db()
    await evidence_engine.ensure_schema()
    await flight_recorder.ensure_schema()
    # Inicializa banco de dados SQLite isolado do HomeSIM (/app/data/homesim.db)
    await init_homesim_db()
    # Inicia Receptor TCP Teltonika FMC650 (Codec 8 Extended) se habilitado
    import os as _os
    if _os.getenv("TELTONIKA_TCP_ENABLED", "1") != "0":
        try:
            await teltonika_tcp_server.start()
        except OSError as exc:
            logger.warning(f"Teltonika TCP Server não iniciado (porta ocupada ou ambiente restrito): {exc}")

    logger.info("╔══════════════════════════════════════════════╗")
    logger.info("║      AgentCarDiag Server — Starting up       ║")
    logger.info(f"║      Versão: {SYSTEM_VERSION:<31} ║")
    logger.info("╠══════════════════════════════════════════════╣")
    logger.info("║  /ws/node/{id}     → Hardware nodes (new)    ║")
    logger.info("║  /ws/esp32         → ESP32 Multi-Device GW   ║")
    logger.info("║  /ws/client        → Browser dashboard       ║")
    logger.info("║  /ws/telemetry     → Telemetry Stream        ║")
    logger.info("║  /api/sessions     → Session management      ║")
    logger.info("║  /api/reports      → Diagnostic Reports      ║")
    logger.info("║  /api/platform     → Engineering Platform v2 ║")
    logger.info("║  /                 → Web UI                  ║")
    logger.info("║  /status           → System status (JSON)    ║")
    logger.info("╚══════════════════════════════════════════════╝")

    yield

    # Encerra Receptor TCP Teltonika e limpa buffer pendente de CAN frames
    await teltonika_tcp_server.stop()
    await db.flush_pending()
    logger.info("AgentCarDiag Server — Shutdown completo")


# ─── Inicialização do FastAPI ─────────────────────────────────────────────────

app = FastAPI(
    title="AgentCarDiag",
    description="Servidor de diagnóstico automotivo em tempo real para ESP32-S3 CAN Sniffer, ÁguiaCar e Osciloscópio",
    version=SYSTEM_VERSION,
    lifespan=lifespan,
)

# ─── Middleware Global de Proteção Externa de Rotas (/api/*) ──────────────────
_PUBLIC_API_PATHS = {
    "/api/auth/login",
    "/api/auth/logout",
    "/api/auth/status",
    "/api/auth/google/config",
    "/api/auth/google/login",
    "/api/auth/google/callback",
}


_WORKSHOP_LAN = ipaddress.ip_network("192.168.0.0/16")


def _is_trusted_local_ip(ip_str: str, request: Request) -> bool:
    # Qualquer requisição vinda via Cloudflare Tunnel (CF-Connecting-IP) é SEMPRE externa
    if request.headers.get("CF-Connecting-IP"):
        return False
    if ip_str in ("127.0.0.1", "::1", "testclient", "localhost"):
        return True
    try:
        ip_obj = ipaddress.ip_address(ip_str)
        # Apenas loopback ou LAN física da oficina (192.168.x.x); NUNCA Docker bridge 172.16.0.0/12
        return ip_obj.is_loopback or (ip_obj in _WORKSHOP_LAN)
    except ValueError:
        return False


@app.middleware("http")
async def api_external_auth_guard(request: Request, call_next):
    """
    Bloqueia com HTTP 401 qualquer chamada externa (internet/Cloudflare) em /api/*
    (GET, POST, PUT, PATCH, DELETE) que não apresente sessão assinada válida
    (cookie cardiag_session, Bearer token ou Basic Auth admin).
    """
    path = request.url.path
    if (
        path.startswith("/api/")
        and request.method in ("GET", "POST", "PUT", "PATCH", "DELETE")
        and path not in _PUBLIC_API_PATHS
    ):
        client_ip = get_client_ip(request)
        if not _is_trusted_local_ip(client_ip, request):
            token = request.cookies.get(SESSION_COOKIE_NAME, "")
            auth_header = request.headers.get("Authorization", "")
            if not token and auth_header.startswith("Bearer "):
                token = auth_header[7:].strip()

            authorized = bool(token and verify_session_token(token))
            if not authorized and auth_header.startswith("Basic "):
                try:
                    raw = base64.b64decode(auth_header[6:].strip()).decode("utf-8")
                    u, p = raw.split(":", 1)
                    authorized = secrets.compare_digest(u, ADMIN_USER) and secrets.compare_digest(p, ADMIN_PASSWORD)
                except Exception:
                    authorized = False

            if not authorized:
                return JSONResponse(
                    status_code=401,
                    content={"detail": "Acesso externo não autorizado. Efetue login em /login."},
                )
    return await call_next(request)

# ─── Registro dos Routers Modulares ───────────────────────────────────────────

# 1. Páginas e Visualizações HTML
app.include_router(views_router)

# 2. Status, Health Check e Metadados do Sistema
app.include_router(system_router)

# 3. Barramento e Streams WebSockets
app.include_router(websockets_router)

# 4. Sessões de Diagnóstico
app.include_router(sessions_router)

# 5. Agente Dev / Chat com Hardware
app.include_router(create_dev_agent_router(gateway_manager))

# 6. ÁguiaCar — Gestão Telemática de Frota
app.include_router(fleet_router)

# 7. Multi-Tenant, Oficinas e Linha de Produção
app.include_router(devices_router)

# 8. Laudos Periciais e Orçamentos com QR Code
app.include_router(reports_router)

# 9. Ponte de Acesso Remoto Celular (diag.anality.me/chat)
app.include_router(remote_bridge_router)

# 10. Atualização Over-The-Air (OTA)
app.include_router(ota_router)

# 11. Validação Cruzada Diagnóstica (CAN + Osciloscópio + IA)
app.include_router(diagnosis_router)

# 12. Reprogramação de Centrais (ECU Flasher UDS 0x34/0x36/0x37 & Seed/Key 0x27)
app.include_router(flasher_router)

# 13. Diagnóstico X-PRO5 / Launch Engine & AuSCrypto
app.include_router(xpro_diag_router)

# 14. Autenticação Multi-Box Honeypot Defense
app.include_router(auth_router)

# 15. Plataforma Integrada de Engenharia Diagnóstica (Epistemic Engine, Knowledge, Flight Recorder, Safety Guard)
app.include_router(platform_router)

# 16. Ponte WebSocket Remota para vLinker MC+ (Etapa 1 Mobile Bridge)
app.include_router(vlinker_bridge_router)

# 17. Laboratório de Treinamento Diagnóstico (Diagnostic Training Mode v1)
app.include_router(training_router)

# 18. Teltonika FMC650 — Monitoramento Preventivo de Caminhões Europeus (J1939 DM1/DM2 + FMS Telltales)
app.include_router(teltonika_router)

# ─── Arquivos Estáticos ───────────────────────────────────────────────────────

app.mount("/static", StaticFiles(directory=str(STATIC_DIR)), name="static")

# ─── Sub-Aplicação ASGI: HomeSIM Sentinel ─────────────────────────────────────
# Rota pública protegida: https://diag.anality.me/homesim
app.mount("/homesim", homesim_app)
