"""
session_manager.py — Persistent Operational Communication Session Manager
- Enforces unique session isolation (never reuses state across different vehicles/VINs).
- Persists session state to SQLite for restart recovery.
- Classifies communication errors (TIMEOUT, NO_RESPONSE, NEGATIVE_RESPONSE, PROTOCOL_MISMATCH,
  UNSUPPORTED_OPERATION, DEVICE_DISCONNECTED, TRANSPORT_ERROR, AUTHENTICATION_ERROR, SAFETY_BLOCKED, INVALID_RESPONSE).
- Retries ONLY safe, idempotent read-only operations; NEVER retries write/coding/programming operations.
"""

from __future__ import annotations

from dataclasses import dataclass, asdict
from datetime import datetime, timezone
import json
import logging
import threading
import time
from typing import Any, Callable, Dict, Optional

from app.core.device_manager import safety_guard
from app.core.knowledge_core import knowledge_core

logger = logging.getLogger("cardiag.core.session_manager")

COMM_SESSION_SCHEMA = """
CREATE TABLE IF NOT EXISTS comm_sessions (
    session_key TEXT PRIMARY KEY,
    vehicle_id TEXT DEFAULT '',
    vci_id TEXT DEFAULT '',
    transport TEXT DEFAULT '',
    protocol TEXT DEFAULT '',
    obd_pin INTEGER DEFAULT 7,
    tx_id TEXT DEFAULT '7E0',
    rx_id TEXT DEFAULT '7E8',
    uds_session_mode TEXT DEFAULT '10 01',
    connection_state TEXT DEFAULT 'DISCONNECTED',
    state_json TEXT NOT NULL,
    updated_at TEXT NOT NULL
);
"""

RETRYABLE_ERROR_CLASSES = {"TIMEOUT", "NO_RESPONSE", "DEVICE_DISCONNECTED", "TRANSPORT_ERROR"}


def classify_comm_error(res: Dict[str, Any]) -> str:
    code = str(res.get("error_code", "")).upper()
    msg = str(res.get("error", "")).upper()
    if "SAFETY" in code or "BLOCKED" in code or "SAFETY_POLICY" in msg:
        return "SAFETY_BLOCKED"
    if "AUTH" in code or "67 04" in msg or "6704" in code:
        return "AUTHENTICATION_ERROR"
    if "TIMEOUT" in code or "TIMEOUT" in msg:
        return "TIMEOUT"
    if "NO_RESPONSE" in code or "NO DATA" in msg:
        return "NO_RESPONSE"
    if "NEGATIVE" in code or "7F " in msg or "NRC" in msg:
        return "NEGATIVE_RESPONSE"
    if "PROTOCOL" in code or "MISMATCH" in code:
        return "PROTOCOL_MISMATCH"
    if "UNSUPPORTED" in code or "NOT_SUPPORTED" in code:
        return "UNSUPPORTED_OPERATION"
    if "DISCONNECT" in code or "OFFLINE" in code or "NOT_CONNECTED" in code:
        return "DEVICE_DISCONNECTED"
    if "INVALID" in code or "CHECKSUM" in code:
        return "INVALID_RESPONSE"
    return "TRANSPORT_ERROR"


@dataclass
class CommunicationSessionState:
    session_key: str = "default"
    vehicle_id: str = ""
    vci_id: Optional[str] = None
    transport: Optional[str] = None
    protocol: Optional[str] = None
    obd_pin: int = 7
    tx_id: str = "7E0"
    rx_id: str = "7E8"
    uds_session_mode: str = "10 01"
    p2_timeout_ms: int = 2000
    avg_latency_ms: float = 0.0
    last_latency_ms: float = 0.0
    last_command: str = ""
    last_transaction_at: float = 0.0
    last_transaction_utc: Optional[str] = None
    connection_state: str = "DISCONNECTED"
    handshake_count: int = 0
    reused_count: int = 0
    recovery_count: int = 0
    transaction_count: int = 0
    last_error: Optional[str] = None
    last_error_class: Optional[str] = None

    def to_dict(self) -> Dict[str, Any]:
        return asdict(self)


class CommunicationSessionManager:
    """Thread-safe, vehicle-isolated, SQLite-persisted Communication Session Manager."""

    def __init__(self, default_ttl_s: float = 180.0) -> None:
        self._default_ttl_s = default_ttl_s
        self._sessions: Dict[str, CommunicationSessionState] = {}
        self._active_key: str = "default"
        self._lock = threading.Lock()
        self._ensure_schema()

    def _ensure_schema(self) -> None:
        with knowledge_core._db() as conn:
            conn.executescript(COMM_SESSION_SCHEMA)
            conn.commit()

    def _persist_state(self, st: CommunicationSessionState) -> None:
        now = datetime.now(timezone.utc).isoformat()
        try:
            with knowledge_core._db() as conn:
                conn.execute(
                    "INSERT OR REPLACE INTO comm_sessions VALUES (?,?,?,?,?,?,?,?,?,?,?,?)",
                    (
                        st.session_key, st.vehicle_id, st.vci_id or "", st.transport or "",
                        st.protocol or "", st.obd_pin, st.tx_id, st.rx_id,
                        st.uds_session_mode, st.connection_state,
                        json.dumps(st.to_dict(), ensure_ascii=False), now,
                    ),
                )
                conn.commit()
        except Exception as exc:
            logger.warning(f"[SessionManager] SQLite persist warning: {exc}")

    def recover_from_disk(self, session_key: str) -> Optional[CommunicationSessionState]:
        with knowledge_core._db() as conn:
            row = conn.execute("SELECT state_json FROM comm_sessions WHERE session_key=?", (session_key,)).fetchone()
        if not row:
            return None
        data = json.loads(row["state_json"])
        st = CommunicationSessionState(**data)
        # After server restart, physical transport must be re-verified before ACTIVE
        if st.connection_state == "ACTIVE":
            st.connection_state = "EXPIRED"
        self._sessions[session_key] = st
        return st

    def get_state(self, session_key: Optional[str] = None) -> CommunicationSessionState:
        key = session_key or self._active_key
        if key not in self._sessions:
            recovered = self.recover_from_disk(key)
            if recovered is None:
                self._sessions[key] = CommunicationSessionState(session_key=key)
        return self._sessions[key]

    def is_session_reusable(
        self,
        vci_id: str,
        protocol: Optional[str] = None,
        obd_pin: int = 7,
        tx_id: str = "7E0",
        rx_id: str = "7E8",
        vehicle_id: str = "",
        session_key: Optional[str] = None,
        ttl_s: Optional[float] = None,
    ) -> bool:
        st = self.get_state(session_key)
        if st.connection_state not in ("INITIALIZED", "ACTIVE"):
            return False
        # Strict vehicle isolation: NEVER reuse session across different vehicles!
        if vehicle_id and st.vehicle_id and st.vehicle_id != vehicle_id:
            return False
        if st.vci_id != vci_id:
            return False
        if protocol and st.protocol and st.protocol != protocol:
            return False
        if st.obd_pin != obd_pin or st.tx_id != tx_id or st.rx_id != rx_id:
            return False
        effective_ttl = ttl_s if ttl_s is not None else self._default_ttl_s
        if st.last_transaction_at > 0 and (time.monotonic() - st.last_transaction_at) > effective_ttl:
            st.connection_state = "EXPIRED"
            return False
        return True

    def ensure_ready(
        self,
        adapter: Any,
        protocol: Optional[str] = None,
        obd_pin: int = 7,
        tx_id: str = "7E0",
        rx_id: str = "7E8",
        vehicle_id: str = "",
        session_key: Optional[str] = None,
        ttl_s: Optional[float] = None,
    ) -> Dict[str, Any]:
        with self._lock:
            st = self.get_state(session_key)
            target_proto = protocol or st.protocol or "ISO_15765_4_CAN_11B_500K"

            if self.is_session_reusable(
                vci_id=adapter.adapter_id,
                protocol=target_proto,
                obd_pin=obd_pin,
                tx_id=tx_id,
                rx_id=rx_id,
                vehicle_id=vehicle_id,
                session_key=session_key,
                ttl_s=ttl_s,
            ) and getattr(adapter, "is_connected", False):
                st.reused_count += 1
                st.connection_state = "ACTIVE"
                self._persist_state(st)
                return {"ok": True, "reused": True, "handshake_performed": False, "state": st.to_dict()}

            was_expired_or_error = st.connection_state in ("EXPIRED", "ERROR")
            if not getattr(adapter, "is_connected", False):
                conn_res = adapter.connect()
                if not conn_res.get("ok", True):
                    st.connection_state = "ERROR"
                    st.last_error = conn_res.get("error", "Falha ao conectar VCI.")
                    st.last_error_class = classify_comm_error(conn_res)
                    self._persist_state(st)
                    return {"ok": False, "reused": False, "error": st.last_error, "error_class": st.last_error_class, "state": st.to_dict()}

            if not getattr(adapter, "_initialized", False) or was_expired_or_error:
                init_res = adapter.initialize()
                if not init_res.get("ok", True):
                    st.connection_state = "ERROR"
                    st.last_error = init_res.get("error", "Falha ao inicializar VCI.")
                    st.last_error_class = classify_comm_error(init_res)
                    self._persist_state(st)
                    return {"ok": False, "reused": False, "error": st.last_error, "error_class": st.last_error_class, "state": st.to_dict()}
                st.handshake_count += 1

            if target_proto:
                proto_res = adapter.select_protocol(protocol=target_proto, obd_pin=obd_pin)
                if not proto_res.get("ok", True):
                    st.connection_state = "ERROR"
                    st.last_error = proto_res.get("error", "Falha ao selecionar protocolo.")
                    st.last_error_class = classify_comm_error(proto_res)
                    self._persist_state(st)
                    return {"ok": False, "reused": False, "error": st.last_error, "error_class": st.last_error_class, "state": st.to_dict()}

            now_mono = time.monotonic()
            if vehicle_id:
                st.vehicle_id = vehicle_id
            st.vci_id = adapter.adapter_id
            st.transport = adapter.transport
            st.protocol = target_proto
            st.obd_pin = obd_pin
            st.tx_id = tx_id
            st.rx_id = rx_id
            st.connection_state = "ACTIVE"
            st.last_transaction_at = now_mono
            st.last_transaction_utc = datetime.now(timezone.utc).isoformat()
            st.last_error = None
            st.last_error_class = None
            if was_expired_or_error:
                st.recovery_count += 1
            self._persist_state(st)
            return {
                "ok": True,
                "reused": False,
                "handshake_performed": True,
                "recovered": was_expired_or_error,
                "state": st.to_dict(),
            }

    def record_transaction(
        self,
        command: str,
        latency_ms: float,
        ok: bool,
        error: Optional[str] = None,
        error_class: Optional[str] = None,
        session_key: Optional[str] = None,
    ) -> None:
        st = self.get_state(session_key)
        st.transaction_count += 1
        st.last_command = command
        st.last_latency_ms = round(latency_ms, 3)
        st.avg_latency_ms = st.last_latency_ms if st.transaction_count == 1 else round((st.avg_latency_ms * 0.8) + (st.last_latency_ms * 0.2), 3)
        st.last_transaction_at = time.monotonic()
        st.last_transaction_utc = datetime.now(timezone.utc).isoformat()
        if ok:
            st.connection_state = "ACTIVE"
            st.last_error = None
            st.last_error_class = None
        else:
            st.last_error = error
            st.last_error_class = error_class
        self._persist_state(st)

    def execute_with_recovery(
        self,
        adapter: Any,
        fn: Callable[[], Dict[str, Any]],
        command_label: str,
        protocol: Optional[str] = None,
        obd_pin: int = 7,
        tx_id: str = "7E0",
        rx_id: str = "7E8",
        vehicle_id: str = "",
        session_key: Optional[str] = None,
        raw_command: str = "",
    ) -> Dict[str, Any]:
        # Check if operation is safe for automatic retry (NEVER retry write/state-changing ops)
        cmd_to_check = raw_command or command_label.replace("PID:", "").replace("DID:", "")
        dec = safety_guard.evaluate_command(cmd_to_check, protocol=protocol or "AUTO", module_id=tx_id)
        safe_to_retry = dec.allowed and dec.classification in ("READ_ONLY", "SESSION_SAFE", "BUS_CONFIG_SAFE")

        ready = self.ensure_ready(
            adapter=adapter, protocol=protocol, obd_pin=obd_pin, tx_id=tx_id, rx_id=rx_id, vehicle_id=vehicle_id, session_key=session_key
        )
        if not ready.get("ok"):
            return ready

        t0 = time.perf_counter()
        res = fn()
        lat_ms = (time.perf_counter() - t0) * 1000.0
        if res.get("ok"):
            self.record_transaction(command_label, lat_ms, ok=True, session_key=session_key)
            return {**res, "session_reused": ready["reused"], "latency_ms": round(lat_ms, 3)}

        err_class = classify_comm_error(res)
        self.record_transaction(command_label, lat_ms, ok=False, error=res.get("error"), error_class=err_class, session_key=session_key)

        if not safe_to_retry or err_class not in RETRYABLE_ERROR_CLASSES:
            return {**res, "error_class": err_class, "recovered": False, "session_reused": ready["reused"], "latency_ms": round(lat_ms, 3)}

        st = self.get_state(session_key)
        st.connection_state = "ERROR"
        logger.warning(f"[SessionManager] Read-only '{command_label}' failed ({err_class}); attempting smart recovery...")
        try:
            adapter.reconnect()
            rec_ready = self.ensure_ready(
                adapter=adapter, protocol=protocol, obd_pin=obd_pin, tx_id=tx_id, rx_id=rx_id, vehicle_id=vehicle_id, session_key=session_key
            )
            if not rec_ready.get("ok"):
                return rec_ready
            t1 = time.perf_counter()
            retry_res = fn()
            lat2_ms = (time.perf_counter() - t1) * 1000.0
            r_err_class = None if retry_res.get("ok") else classify_comm_error(retry_res)
            self.record_transaction(command_label, lat2_ms, ok=bool(retry_res.get("ok")), error=retry_res.get("error"), error_class=r_err_class, session_key=session_key)
            return {**retry_res, "error_class": r_err_class, "recovered": True, "latency_ms": round(lat2_ms, 3)}
        except Exception as exc:
            self.record_transaction(command_label, lat_ms, ok=False, error=str(exc), error_class="TRANSPORT_ERROR", session_key=session_key)
            return {"ok": False, "error": str(exc), "error_class": "TRANSPORT_ERROR", "recovered": False}

    def mark_disconnected(self, session_key: Optional[str] = None) -> None:
        st = self.get_state(session_key)
        st.connection_state = "DISCONNECTED"
        self._persist_state(st)

    def invalidate(self, session_key: Optional[str] = None) -> None:
        st = self.get_state(session_key)
        st.connection_state = "EXPIRED"
        self._persist_state(st)


comm_session_manager = CommunicationSessionManager()
