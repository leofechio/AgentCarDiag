"""
session_manager.py — Persistent Operational Communication Session Manager
Maintains active VCI, transport, protocol, OBD pin, TX/RX addresses, UDS session,
timing/latency stats, connection state, session reuse, and smart recovery.
"""

from __future__ import annotations

from dataclasses import dataclass, asdict
from datetime import datetime, timezone
import logging
import time
from typing import Any, Callable, Dict, Optional

logger = logging.getLogger("cardiag.core.session_manager")


@dataclass
class CommunicationSessionState:
    session_key: str = "default"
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
    connection_state: str = "DISCONNECTED"  # DISCONNECTED | CONNECTED | INITIALIZED | ACTIVE | EXPIRED | ERROR
    handshake_count: int = 0
    reused_count: int = 0
    recovery_count: int = 0
    transaction_count: int = 0
    last_error: Optional[str] = None

    def to_dict(self) -> Dict[str, Any]:
        return asdict(self)


class CommunicationSessionManager:
    """
    Manages persistent operational state of VCI/ECU communication:
    - Reuses valid active sessions without repeating handshakes.
    - Tracks timing, latency, and last transaction.
    - Recovers automatically when a session expires or fails.
    """

    def __init__(self, default_ttl_s: float = 180.0) -> None:
        self._default_ttl_s = default_ttl_s
        self._sessions: Dict[str, CommunicationSessionState] = {}
        self._active_key: str = "default"

    def get_state(self, session_key: Optional[str] = None) -> CommunicationSessionState:
        key = session_key or self._active_key
        if key not in self._sessions:
            self._sessions[key] = CommunicationSessionState(session_key=key)
        return self._sessions[key]

    def is_session_reusable(
        self,
        vci_id: str,
        protocol: Optional[str] = None,
        obd_pin: int = 7,
        tx_id: str = "7E0",
        rx_id: str = "7E8",
        session_key: Optional[str] = None,
        ttl_s: Optional[float] = None,
    ) -> bool:
        st = self.get_state(session_key)
        if st.connection_state not in ("INITIALIZED", "ACTIVE"):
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
        session_key: Optional[str] = None,
        ttl_s: Optional[float] = None,
    ) -> Dict[str, Any]:
        """
        Ensures the VCI adapter is connected, initialized, and configured for the target
        protocol/pin/addresses. Reuses valid active sessions to avoid repeated handshakes.
        """
        st = self.get_state(session_key)
        target_proto = protocol or st.protocol or "ISO_15765_4_CAN_11B_500K"

        if self.is_session_reusable(
            vci_id=adapter.adapter_id,
            protocol=target_proto,
            obd_pin=obd_pin,
            tx_id=tx_id,
            rx_id=rx_id,
            session_key=session_key,
            ttl_s=ttl_s,
        ) and getattr(adapter, "is_connected", False):
            st.reused_count += 1
            st.connection_state = "ACTIVE"
            return {
                "ok": True,
                "reused": True,
                "handshake_performed": False,
                "state": st.to_dict(),
            }

        # Need connect + initialize + select_protocol
        was_expired_or_error = st.connection_state in ("EXPIRED", "ERROR")
        if not getattr(adapter, "is_connected", False):
            conn_res = adapter.connect()
            if not conn_res.get("ok", True):
                st.connection_state = "ERROR"
                st.last_error = conn_res.get("error", "Falha ao conectar VCI.")
                return {"ok": False, "reused": False, "error": st.last_error, "state": st.to_dict()}

        if not getattr(adapter, "_initialized", False) or was_expired_or_error:
            init_res = adapter.initialize()
            if not init_res.get("ok", True):
                st.connection_state = "ERROR"
                st.last_error = init_res.get("error", "Falha ao inicializar VCI.")
                return {"ok": False, "reused": False, "error": st.last_error, "state": st.to_dict()}
            st.handshake_count += 1

        if target_proto:
            proto_res = adapter.select_protocol(protocol=target_proto, obd_pin=obd_pin)
            if not proto_res.get("ok", True):
                st.connection_state = "ERROR"
                st.last_error = proto_res.get("error", "Falha ao selecionar protocolo.")
                return {"ok": False, "reused": False, "error": st.last_error, "state": st.to_dict()}

        now_mono = time.monotonic()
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
        if was_expired_or_error:
            st.recovery_count += 1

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
        session_key: Optional[str] = None,
    ) -> None:
        st = self.get_state(session_key)
        st.transaction_count += 1
        st.last_command = command
        st.last_latency_ms = round(latency_ms, 3)
        if st.transaction_count == 1:
            st.avg_latency_ms = st.last_latency_ms
        else:
            st.avg_latency_ms = round((st.avg_latency_ms * 0.8) + (st.last_latency_ms * 0.2), 3)
        st.last_transaction_at = time.monotonic()
        st.last_transaction_utc = datetime.now(timezone.utc).isoformat()
        if ok:
            st.connection_state = "ACTIVE"
            st.last_error = None
        else:
            st.last_error = error

    def execute_with_recovery(
        self,
        adapter: Any,
        fn: Callable[[], Dict[str, Any]],
        command_label: str,
        protocol: Optional[str] = None,
        obd_pin: int = 7,
        tx_id: str = "7E0",
        rx_id: str = "7E8",
        session_key: Optional[str] = None,
    ) -> Dict[str, Any]:
        """
        Executes a VCI operation on an active session; if it fails due to transient
        connection/timeout error, recovers the session once and retries.
        """
        ready = self.ensure_ready(
            adapter=adapter,
            protocol=protocol,
            obd_pin=obd_pin,
            tx_id=tx_id,
            rx_id=rx_id,
            session_key=session_key,
        )
        if not ready.get("ok"):
            return ready

        t0 = time.perf_counter()
        res = fn()
        lat_ms = (time.perf_counter() - t0) * 1000.0
        if res.get("ok"):
            self.record_transaction(command_label, lat_ms, ok=True, session_key=session_key)
            return {**res, "session_reused": ready["reused"], "latency_ms": round(lat_ms, 3)}

        err_code = str(res.get("error_code", "")).upper()
        if err_code in ("SAFETY_BLOCKED", "VCI_AUTH_REQUIRED_6704"):
            self.record_transaction(command_label, lat_ms, ok=False, error=res.get("error"), session_key=session_key)
            return {**res, "session_reused": ready["reused"], "latency_ms": round(lat_ms, 3)}

        # Attempt smart recovery once
        st = self.get_state(session_key)
        st.connection_state = "ERROR"
        logger.warning(f"[SessionManager] Transaction '{command_label}' failed ({err_code}); attempting smart recovery...")
        try:
            adapter.reconnect()
            rec_ready = self.ensure_ready(
                adapter=adapter,
                protocol=protocol,
                obd_pin=obd_pin,
                tx_id=tx_id,
                rx_id=rx_id,
                session_key=session_key,
            )
            if not rec_ready.get("ok"):
                return rec_ready
            t1 = time.perf_counter()
            retry_res = fn()
            lat2_ms = (time.perf_counter() - t1) * 1000.0
            self.record_transaction(
                command_label,
                lat2_ms,
                ok=bool(retry_res.get("ok")),
                error=retry_res.get("error"),
                session_key=session_key,
            )
            return {**retry_res, "recovered": True, "latency_ms": round(lat2_ms, 3)}
        except Exception as exc:
            self.record_transaction(command_label, lat_ms, ok=False, error=str(exc), session_key=session_key)
            return {"ok": False, "error": str(exc), "recovered": False}

    def mark_disconnected(self, session_key: Optional[str] = None) -> None:
        st = self.get_state(session_key)
        st.connection_state = "DISCONNECTED"

    def invalidate(self, session_key: Optional[str] = None) -> None:
        st = self.get_state(session_key)
        st.connection_state = "EXPIRED"


comm_session_manager = CommunicationSessionManager()
