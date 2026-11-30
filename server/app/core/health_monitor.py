"""
health_monitor.py — System Health Monitor, Connection Manager Facade & Session Manager Facade
AgentCarDiag Core Engineering Platform (Etapas 2 & 3)
"""

from __future__ import annotations

from datetime import datetime, timezone
import logging
import shutil
import time
from pathlib import Path
from typing import Any, Dict, List, Optional

from app.config import DB_PATH, SYSTEM_VERSION
from app import database as db
from app.websocket_manager import manager as ws_connection_manager, gateway_manager
from app.core.event_bus import event_bus
from app.core.device_manager import device_manager

logger = logging.getLogger("cardiag.core.health_monitor")

_START_TIME = time.monotonic()


class SessionManagerFacade:
    """
    High-level Session Manager wrapping persistent storage (database.py),
    event bus notifications, and flight recorder recovery.
    """

    async def create_diagnostic_session(
        self,
        name: str,
        vehicle_profile: str = "vw_group",
        notes: str = "",
    ) -> Dict[str, Any]:
        session = await db.create_session(name=name, notes=notes, vehicle_profile=vehicle_profile)
        await event_bus.publish(
            topic="session.created",
            payload={"session_id": session["id"], "name": name, "vehicle_profile": vehicle_profile},
            source="session_manager",
            session_id=session["id"],
        )
        return session

    async def get_active_session(self) -> Optional[Dict[str, Any]]:
        sid = await db.get_active_session_id()
        if not sid:
            return None
        return await db.get_session(sid)

    async def list_all_sessions(self) -> List[Dict[str, Any]]:
        return await db.list_sessions()


class HealthMonitor:
    """
    Monitors end-to-end health, telemetry integrity, disk/spool buffers,
    WebSocket connections, and hardware nodes.
    """

    async def get_comprehensive_health(self) -> Dict[str, Any]:
        uptime_s = round(time.monotonic() - _START_TIME, 2)
        can_buf = db.get_can_buffer_status()
        eb_metrics = event_bus.get_metrics()
        ws_status = ws_connection_manager.get_status()
        gw_status = gateway_manager.get_status_payload()

        db_file = Path(DB_PATH)
        db_exists = db_file.exists()
        db_size_bytes = db_file.stat().st_size if db_exists else 0
        try:
            disk = shutil.disk_usage(db_file.parent if db_exists else Path("."))
            disk_free_mb = round(disk.free / (1024 * 1024), 2)
        except Exception:
            disk_free_mb = -1.0

        active_session_id = await db.get_active_session_id()

        # Evaluate overall health status
        alerts: List[str] = []
        if can_buf.get("overflow_alert"):
            alerts.append("CAN_BUFFER_OVERFLOW_ALERT")
        if can_buf.get("spool_saturation_alert"):
            alerts.append("CAN_SPOOL_SATURATION_ALERT")
        if eb_metrics.get("subscriber_errors", 0) > 0:
            alerts.append("EVENT_BUS_SUBSCRIBER_ERRORS")
        if 0 <= disk_free_mb < 50.0:
            alerts.append("LOW_DISK_SPACE_WARNING")

        overall_status = "HEALTHY" if not alerts else "DEGRADED"

        return {
            "status": overall_status,
            "version": SYSTEM_VERSION,
            "timestamp": datetime.now(timezone.utc).isoformat(),
            "uptime_seconds": uptime_s,
            "active_session_id": active_session_id,
            "alerts": alerts,
            "storage": {
                "db_path": str(DB_PATH),
                "db_exists": db_exists,
                "db_size_bytes": db_size_bytes,
                "disk_free_mb": disk_free_mb,
                "can_buffer": can_buf,
            },
            "event_bus": eb_metrics,
            "connections": {
                "websocket_manager": ws_status,
                "gateway": gw_status,
            },
            "devices": device_manager.list_devices(),
        }


session_manager = SessionManagerFacade()
health_monitor = HealthMonitor()
