"""
vlinker_bridge.py — Ponte WebSocket Remota para Vgate vLinker MC+ (Etapa 1.1 Hardened)
AgentCarDiag Server

Endpoints:
- /ws/vlinker-phone        : Conexão do celular (ou simulador) que opera o BLE GATT do vLinker.
- /ws/vlinker-internal     : Conexão local/autenticada do motor Python (VLinkerRemoteWS).
- /api/vlinker-bridge/status : Status resumido das pontes ativas (protegido por verify_credentials).

NOTA OPERACIONAL (SINGLE-WORKER OBRIGATÓRIO):
- O estado das pontes (VLinkerBridgeManager._adapters) é mantido em memória local do processo
  para garantir latência mínima e lock estrito por adaptador físico (asyncio.Lock).
- Execute o servidor com UM ÚNICO worker Uvicorn (WEB_CONCURRENCY=1 / sem --workers > 1).

Compatibilidade de Autenticação:
- Se VLINKER_PHONE_TOKEN estiver definido, /ws/vlinker-phone EXIGE esse token (ou cookie cardiag_session);
  WS_TOKEN NÃO contorna VLINKER_PHONE_TOKEN.
- Se VLINKER_INTERNAL_TOKEN estiver definido, /ws/vlinker-internal EXIGE esse token (mesmo em loopback);
  WS_TOKEN NÃO contorna VLINKER_INTERNAL_TOKEN.
- Compatibilidade legada: somente quando o token específico do endpoint NÃO estiver configurado,
  aceita-se WS_TOKEN (ou loopback direto sem headers de proxy).
"""

from __future__ import annotations

import asyncio
import json
import logging
import os
import re
import secrets
import time
import uuid
from collections import OrderedDict
from dataclasses import dataclass, field
from typing import Any, Dict, Optional

from fastapi import APIRouter, Depends, Query, WebSocket, WebSocketDisconnect

from app.config import WS_TOKEN
from app.dependencies import verify_credentials
from app.routers.websockets import _PROXY_FORWARD_HEADERS

logger = logging.getLogger("cardiag.vlinker_bridge")

router = APIRouter(tags=["vLinker Mobile Bridge"])

_LOCAL_HOSTS = ("127.0.0.1", "::1", "::ffff:127.0.0.1", "localhost", "testclient")
_SAFE_ID_RE = re.compile(r"^[A-Za-z0-9._-]{1,64}$")
MAX_WS_BRIDGE_BYTES = 16384
MAX_CMD_CHARS = 512
MAX_TRACKED_REQ_IDS = 2048
MAX_UNCERTAIN_REQ_IDS = 512


def validate_single_worker_mode() -> None:
    """Impede execução silenciosa com múltiplos workers Uvicorn enquanto o estado estiver em memória."""
    concurrency_raw = os.getenv("WEB_CONCURRENCY", "").strip()
    if concurrency_raw.isdigit() and int(concurrency_raw) > 1:
        raise RuntimeError(
            f"vlinker_bridge requer execução single-worker (WEB_CONCURRENCY=1), "
            f"mas WEB_CONCURRENCY={concurrency_raw} foi detectado."
        )


def _is_valid_identifier(value: str, allow_empty: bool = False) -> bool:
    if value == "":
        return allow_empty
    return bool(_SAFE_ID_RE.fullmatch(value))


def _is_valid_command(cmd_text: str) -> bool:
    if not cmd_text or len(cmd_text) > MAX_CMD_CHARS:
        return False
    return not any(ord(ch) < 32 for ch in cmd_text)


def _bounded_add(store: OrderedDict[str, float], key: str, max_size: int) -> None:
    store[key] = time.monotonic()
    store.move_to_end(key)
    while len(store) > max_size:
        store.popitem(last=False)


def _extract_ws_token(websocket: WebSocket, query_token: Optional[str] = None) -> Optional[str]:
    if query_token and query_token.strip():
        return query_token.strip()
    hdrs = getattr(websocket, "headers", None) or {}
    tok = hdrs.get("x-device-token") or hdrs.get("x-internal-token")
    if tok and tok.strip():
        return tok.strip()
    auth = hdrs.get("authorization", "")
    if auth.lower().startswith("bearer "):
        return auth[7:].strip()
    return None


def _is_direct_local(websocket: WebSocket) -> bool:
    hdrs = getattr(websocket, "headers", None) or {}
    has_proxy_hdr = any(h in hdrs for h in _PROXY_FORWARD_HEADERS)
    client_host = getattr(websocket.client, "host", "") if websocket.client else ""
    return (client_host in _LOCAL_HOSTS) and (not has_proxy_hdr)


def authorize_phone_ws(websocket: WebSocket, query_token: Optional[str] = None) -> bool:
    """
    Autenticação isolada para /ws/vlinker-phone:
    - Se VLINKER_PHONE_TOKEN estiver configurado, exige VLINKER_PHONE_TOKEN (ou cookie cardiag_session).
      WS_TOKEN NÃO é aceito quando VLINKER_PHONE_TOKEN está configurado.
    - Caso contrário (modo legado), aceita WS_TOKEN, cookie cardiag_session ou loopback direto sem proxy.
    """
    tok = _extract_ws_token(websocket, query_token)
    phone_token = os.getenv("VLINKER_PHONE_TOKEN", "").strip()

    cookies = getattr(websocket, "cookies", None) or {}
    sess_cookie = cookies.get("cardiag_session")
    if sess_cookie:
        try:
            from app.security.honeypot_auth import verify_session_token
            if verify_session_token(sess_cookie):
                return True
        except Exception:
            pass

    if phone_token:
        return bool(tok and secrets.compare_digest(tok, phone_token))

    # Compatibilidade legada (nenhum VLINKER_PHONE_TOKEN configurado)
    if tok and WS_TOKEN and secrets.compare_digest(tok, WS_TOKEN):
        return True
    return _is_direct_local(websocket)


def authorize_internal_ws(websocket: WebSocket, query_token: Optional[str] = None) -> bool:
    """
    Autenticação isolada para /ws/vlinker-internal:
    - Se VLINKER_INTERNAL_TOKEN estiver configurado, EXIGE esse token (inclusive em loopback).
      WS_TOKEN NÃO é aceito quando VLINKER_INTERNAL_TOKEN está configurado.
    - Caso contrário (modo legado), aceita loopback local direto (sem proxy) ou WS_TOKEN.
    """
    tok = _extract_ws_token(websocket, query_token)
    internal_token = os.getenv("VLINKER_INTERNAL_TOKEN", "").strip()

    if internal_token:
        return bool(tok and secrets.compare_digest(tok, internal_token))

    # Compatibilidade legada (nenhum VLINKER_INTERNAL_TOKEN configurado)
    if _is_direct_local(websocket):
        return True
    if tok and WS_TOKEN and secrets.compare_digest(tok, WS_TOKEN):
        return True
    return False


@dataclass
class AdapterBridgeState:
    device_id: str
    phone_ws: Optional[WebSocket] = None
    internal_ws: Optional[WebSocket] = None
    active_session_id: Optional[str] = None
    ble_state: str = "disconnected"  # disconnected | connecting | ready | idle | error
    needs_recovery: bool = False
    recovery_nonce: Optional[str] = None
    tx_lock: asyncio.Lock = field(default_factory=asyncio.Lock)
    active_req_id: Optional[str] = None
    active_future: Optional[asyncio.Future] = None
    seen_req_ids: OrderedDict[str, float] = field(default_factory=OrderedDict)
    uncertain_req_ids: OrderedDict[str, float] = field(default_factory=OrderedDict)
    late_responses_discarded: int = 0
    last_phone_heartbeat: float = 0.0
    last_internal_heartbeat: float = 0.0

    def trigger_recovery(self, req_id: Optional[str] = None) -> None:
        if req_id:
            _bounded_add(self.uncertain_req_ids, req_id, MAX_UNCERTAIN_REQ_IDS)
        self.needs_recovery = True
        self.recovery_nonce = f"rec-{uuid.uuid4().hex[:12]}"

    def clear_recovery_if_valid(self, msg: Dict[str, Any]) -> bool:
        if not self.needs_recovery:
            return True
        provided_nonce = msg.get("recovery_nonce")
        prompt_confirmed = msg.get("ble_prompt_confirmed") is True
        if self.recovery_nonce and provided_nonce == self.recovery_nonce:
            self.needs_recovery = False
            self.recovery_nonce = None
            return True
        if prompt_confirmed and msg.get("ble_state") in ("idle", "ready"):
            self.needs_recovery = False
            self.recovery_nonce = None
            return True
        return False

    def fail_active_transaction(self, error_code: str, uncertain: bool = False) -> None:
        req_id = self.active_req_id
        fut = self.active_future
        if req_id and uncertain:
            self.trigger_recovery(req_id)
        self.active_req_id = None
        self.active_future = None
        if fut and not fut.done():
            fut.set_result(
                {
                    "type": "cmd_result",
                    "req_id": req_id,
                    "raw": "",
                    "ble_ms": 0.0,
                    "error": error_code,
                    "uncertain": uncertain,
                }
            )


class VLinkerBridgeManager:
    """Gerencia pontes isoladas por device_id entre celular e motor Python."""

    def __init__(self) -> None:
        self._adapters: Dict[str, AdapterBridgeState] = {}

    def get_or_create(self, device_id: str) -> AdapterBridgeState:
        if device_id not in self._adapters:
            self._adapters[device_id] = AdapterBridgeState(device_id=device_id)
        return self._adapters[device_id]

    def reset_all(self) -> None:
        """Utilitário para limpeza determinística em testes."""
        self._adapters.clear()

    def status_snapshot(self) -> Dict[str, Any]:
        return {
            dev_id: {
                "phone_connected": st.phone_ws is not None,
                "internal_connected": st.internal_ws is not None,
                "active_session_id": st.active_session_id,
                "ble_state": st.ble_state,
                "needs_recovery": st.needs_recovery,
                "active_req_id": st.active_req_id,
                "uncertain_count": len(st.uncertain_req_ids),
                "late_responses_discarded": st.late_responses_discarded,
            }
            for dev_id, st in self._adapters.items()
        }

    async def execute_command(
        self,
        state: AdapterBridgeState,
        req_id: str,
        cmd_text: str,
        timeout_ms: int,
    ) -> Dict[str, Any]:
        if not _is_valid_identifier(req_id):
            return {
                "type": "cmd_result",
                "req_id": req_id,
                "raw": "",
                "ble_ms": 0.0,
                "error": "INVALID_REQ_ID",
                "uncertain": False,
            }

        if not _is_valid_command(cmd_text):
            return {
                "type": "cmd_result",
                "req_id": req_id,
                "raw": "",
                "ble_ms": 0.0,
                "error": "INVALID_COMMAND_PAYLOAD",
                "uncertain": False,
            }

        if req_id in state.seen_req_ids:
            return {
                "type": "cmd_result",
                "req_id": req_id,
                "raw": "",
                "ble_ms": 0.0,
                "error": "DUPLICATE_REQ_ID",
                "uncertain": False,
            }

        async with state.tx_lock:
            if req_id in state.seen_req_ids:
                return {
                    "type": "cmd_result",
                    "req_id": req_id,
                    "raw": "",
                    "ble_ms": 0.0,
                    "error": "DUPLICATE_REQ_ID",
                    "uncertain": False,
                }
            _bounded_add(state.seen_req_ids, req_id, MAX_TRACKED_REQ_IDS)

            if state.phone_ws is None:
                return {
                    "type": "cmd_result",
                    "req_id": req_id,
                    "raw": "",
                    "ble_ms": 0.0,
                    "error": "PHONE_OFFLINE",
                    "uncertain": False,
                }

            if state.needs_recovery:
                return {
                    "type": "cmd_result",
                    "req_id": req_id,
                    "raw": "",
                    "ble_ms": 0.0,
                    "error": "ADAPTER_NEEDS_RECOVERY",
                    "uncertain": False,
                }

            if state.ble_state not in ("ready", "idle"):
                return {
                    "type": "cmd_result",
                    "req_id": req_id,
                    "raw": "",
                    "ble_ms": 0.0,
                    "error": f"BLE_NOT_READY:{state.ble_state}",
                    "uncertain": False,
                }

            loop = asyncio.get_running_loop()
            fut: asyncio.Future = loop.create_future()
            state.active_req_id = req_id
            state.active_future = fut

            timeout_s = max(0.2, min(60.0, float(timeout_ms) / 1000.0))
            deadline = loop.time() + timeout_s

            try:
                await state.phone_ws.send_json(
                    {
                        "type": "cmd",
                        "req_id": req_id,
                        "cmd": cmd_text,
                        "timeout_ms": int(timeout_s * 1000),
                    }
                )
            except Exception as exc:
                logger.warning(f"[Bridge:{state.device_id}] Falha ao enviar req_id={req_id} ao celular: {exc}")
                state.fail_active_transaction("UNCERTAIN_RESULT_PHONE_SEND_ERROR", uncertain=True)
                return fut.result()

            try:
                remaining = max(0.05, deadline - loop.time())
                result = await asyncio.wait_for(fut, timeout=remaining)
                return result
            except asyncio.TimeoutError:
                logger.warning(f"[Bridge:{state.device_id}] Deadline expirado para req_id={req_id}")
                state.trigger_recovery(req_id)
                state.active_req_id = None
                state.active_future = None
                return {
                    "type": "cmd_result",
                    "req_id": req_id,
                    "raw": "",
                    "ble_ms": float(timeout_ms),
                    "error": "TIMEOUT",
                    "uncertain": True,
                }


bridge_manager = VLinkerBridgeManager()


@router.get("/api/vlinker-bridge/status")
async def get_vlinker_bridge_status(_user: dict = Depends(verify_credentials)):
    return {"adapters": bridge_manager.status_snapshot()}


@router.websocket("/ws/vlinker-phone")
async def vlinker_phone_ws(
    websocket: WebSocket,
    device_id: str = Query(default="default_vlinker"),
    session_id: str = Query(default=""),
    token: Optional[str] = Query(default=None),
):
    validate_single_worker_mode()
    if not _is_valid_identifier(device_id) or not _is_valid_identifier(session_id, allow_empty=True):
        await websocket.close(code=1008)
        return

    if not authorize_phone_ws(websocket, query_token=token):
        await websocket.close(code=1008)
        return

    state = bridge_manager.get_or_create(device_id)
    if session_id and state.active_session_id and state.active_session_id != session_id:
        await websocket.accept()
        await websocket.send_json(
            {
                "type": "error",
                "error": "SESSION_ISOLATION_VIOLATION",
                "detail": f"Adaptador {device_id} vinculado à sessão {state.active_session_id}.",
            }
        )
        await websocket.close(code=1008)
        return

    await websocket.accept()
    state.phone_ws = websocket
    if session_id:
        state.active_session_id = session_id
    state.last_phone_heartbeat = time.monotonic()

    await websocket.send_json(
        {
            "type": "bridge_ack",
            "device_id": device_id,
            "session_id": state.active_session_id or "",
            "needs_recovery": state.needs_recovery,
            "recovery_nonce": state.recovery_nonce,
        }
    )

    try:
        while True:
            raw_text = await websocket.receive_text()
            if len(raw_text.encode("utf-8")) > MAX_WS_BRIDGE_BYTES:
                await websocket.send_json({"type": "error", "error": "PAYLOAD_TOO_LARGE"})
                await websocket.close(code=1009)
                break

            try:
                msg = json.loads(raw_text)
            except json.JSONDecodeError:
                await websocket.send_json({"type": "error", "error": "INVALID_JSON"})
                continue

            if not isinstance(msg, dict):
                await websocket.send_json({"type": "error", "error": "INVALID_MESSAGE_FORMAT"})
                continue

            msg_type = msg.get("type")
            if msg_type == "ping":
                state.last_phone_heartbeat = time.monotonic()
                await websocket.send_json({"type": "pong", "ts": time.time()})

            elif msg_type == "ble_status":
                new_ble = str(msg.get("ble_state", "disconnected"))
                if new_ble not in ("disconnected", "connecting", "ready", "idle", "error"):
                    await websocket.send_json({"type": "error", "error": "INVALID_BLE_STATE"})
                    continue
                state.ble_state = new_ble
                if state.needs_recovery and (msg.get("recovered") is True or new_ble == "idle"):
                    state.clear_recovery_if_valid(msg)
                if new_ble == "disconnected" and state.active_req_id is not None:
                    state.fail_active_transaction("UNCERTAIN_RESULT_BLE_DISCONNECTED", uncertain=True)

            elif msg_type == "cmd_result":
                req_id = msg.get("req_id")
                if (
                    isinstance(req_id, str)
                    and req_id == state.active_req_id
                    and req_id not in state.uncertain_req_ids
                    and state.active_future is not None
                    and not state.active_future.done()
                ):
                    fut = state.active_future
                    state.active_req_id = None
                    state.active_future = None
                    state.needs_recovery = False
                    state.recovery_nonce = None
                    fut.set_result(
                        {
                            "type": "cmd_result",
                            "req_id": req_id,
                            "raw": str(msg.get("raw", "")),
                            "ble_ms": float(msg.get("ble_ms", 0.0)),
                            "error": msg.get("error"),
                            "uncertain": False,
                        }
                    )
                else:
                    state.late_responses_discarded += 1
                    logger.warning(
                        f"[Bridge:{device_id}] Resposta atrasada/órfã descartada para req_id={req_id} "
                        f"(ativo={state.active_req_id})"
                    )
                    if msg.get("ble_idle") is True and msg.get("ble_prompt_confirmed") is True:
                        state.needs_recovery = False
                        state.recovery_nonce = None

    except WebSocketDisconnect:
        pass
    except Exception as exc:
        logger.warning(f"[Bridge:{device_id}] Erro no WS celular: {exc}")
    finally:
        if state.phone_ws is websocket:
            state.phone_ws = None
            state.ble_state = "disconnected"
            if state.active_req_id is not None:
                state.fail_active_transaction("UNCERTAIN_RESULT_PHONE_DISCONNECTED", uncertain=True)


@router.websocket("/ws/vlinker-internal")
async def vlinker_internal_ws(
    websocket: WebSocket,
    device_id: str = Query(default="default_vlinker"),
    session_id: str = Query(default=""),
    token: Optional[str] = Query(default=None),
):
    validate_single_worker_mode()
    if not _is_valid_identifier(device_id) or not _is_valid_identifier(session_id, allow_empty=True):
        await websocket.close(code=1008)
        return

    if not authorize_internal_ws(websocket, query_token=token):
        await websocket.close(code=1008)
        return

    state = bridge_manager.get_or_create(device_id)

    if session_id and state.active_session_id and state.active_session_id != session_id:
        await websocket.accept()
        await websocket.send_json(
            {
                "type": "error",
                "error": "SESSION_ISOLATION_VIOLATION",
                "detail": f"Adaptador {device_id} pertence à sessão {state.active_session_id}.",
            }
        )
        await websocket.close(code=1008)
        return

    if state.internal_ws is not None:
        await websocket.accept()
        await websocket.send_json(
            {
                "type": "error",
                "error": "ADAPTER_BUSY",
                "detail": f"Já existe um cliente conectado ao adaptador {device_id}.",
            }
        )
        await websocket.close(code=1008)
        return

    await websocket.accept()
    state.internal_ws = websocket
    if session_id:
        state.active_session_id = session_id
    state.last_internal_heartbeat = time.monotonic()

    await websocket.send_json(
        {
            "type": "bridge_ready",
            "device_id": device_id,
            "session_id": state.active_session_id or "",
            "phone_connected": state.phone_ws is not None,
            "ble_state": state.ble_state,
            "needs_recovery": state.needs_recovery,
        }
    )

    try:
        while True:
            raw_text = await websocket.receive_text()
            if len(raw_text.encode("utf-8")) > MAX_WS_BRIDGE_BYTES:
                await websocket.send_json({"type": "error", "error": "PAYLOAD_TOO_LARGE"})
                await websocket.close(code=1009)
                break

            try:
                msg = json.loads(raw_text)
            except json.JSONDecodeError:
                await websocket.send_json({"type": "error", "error": "INVALID_JSON"})
                continue

            if not isinstance(msg, dict):
                await websocket.send_json({"type": "error", "error": "INVALID_MESSAGE_FORMAT"})
                continue

            msg_type = msg.get("type")
            if msg_type == "ping":
                state.last_internal_heartbeat = time.monotonic()
                await websocket.send_json({"type": "pong", "ts": time.time()})

            elif msg_type == "cmd":
                req_id = str(msg.get("req_id", "")).strip()
                cmd_text = str(msg.get("cmd", "")).strip()
                try:
                    timeout_ms = int(msg.get("timeout_ms", 5500))
                except (TypeError, ValueError):
                    await websocket.send_json({"type": "error", "error": "INVALID_TIMEOUT"})
                    continue

                result = await bridge_manager.execute_command(state, req_id, cmd_text, timeout_ms)
                await websocket.send_json(result)

    except WebSocketDisconnect:
        pass
    except Exception as exc:
        logger.warning(f"[Bridge:{device_id}] Erro no WS interno: {exc}")
    finally:
        if state.internal_ws is websocket:
            state.internal_ws = None
            if not session_id and state.phone_ws is None:
                state.active_session_id = None
