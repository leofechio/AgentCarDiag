"""
flight_recorder.py — Adaptive Flight Recorder, Circular Buffer, Event Markers, Recovery & Multi-Device Sync
AgentCarDiag Core Engineering Platform (Etapa 7)
"""

from __future__ import annotations

from collections import deque
from dataclasses import dataclass, field, asdict
from datetime import datetime, timezone
import json
import logging
import os
from pathlib import Path
import time
import uuid
from typing import Any, Deque, Dict, List, Optional

import aiosqlite
from app.config import DB_PATH

logger = logging.getLogger("cardiag.core.flight_recorder")

FLIGHT_SCHEMA_SQL = """
CREATE TABLE IF NOT EXISTS flight_recordings (
    recording_id    TEXT PRIMARY KEY,
    session_id      TEXT NOT NULL,
    profile         TEXT NOT NULL,
    protocol        TEXT NOT NULL,
    status          TEXT NOT NULL DEFAULT 'RECORDING',
    sample_count    INTEGER NOT NULL DEFAULT 0,
    markers_json    TEXT DEFAULT '[]',
    metadata_json   TEXT DEFAULT '{}',
    jsonl_path      TEXT NOT NULL,
    started_at      TEXT NOT NULL,
    updated_at      TEXT NOT NULL
);
CREATE INDEX IF NOT EXISTS idx_flight_rec_session ON flight_recordings(session_id, started_at);
"""


@dataclass
class FlightSample:
    sample_no: int
    session_id: str
    timestamp: str
    mono_ms: float
    device_id: str
    protocol: str
    polling_mode: str  # 'NORMAL_ADAPTIVE' | 'FAST_TRANSIENT'
    interval_ms: int
    values: Dict[str, Any]
    raw_hex_map: Dict[str, str] = field(default_factory=dict)
    derived: Dict[str, float] = field(default_factory=dict)
    active_markers: List[str] = field(default_factory=list)

    def to_dict(self) -> Dict[str, Any]:
        return asdict(self)


@dataclass
class FlightEventMarker:
    marker_id: str
    session_id: str
    sample_no: int
    timestamp: str
    mono_ms: float
    marker_type: str  # 'AUTO_ANOMALY' | 'OPERATOR_MANUAL' | 'SCOPE_SYNC'
    code: str
    description: str
    snapshot: Dict[str, Any] = field(default_factory=dict)

    def to_dict(self) -> Dict[str, Any]:
        return asdict(self)


class TemporalSyncEngine:
    """
    Evaluates and aligns timestamps across heterogeneous diagnostic equipment:
    - Vgate vLinker MC+ (BLE GATT latency ~25-60 ms)
    - Launch DBScar VII (USB CDC latency ~4-12 ms / BLE ~20-45 ms)
    - Hantek 1008C Oscilloscope (USB Bulk 400 kHz burst)
    - ESP32-S3 Nodes (WebSocket ping/pong RTT/2 offset)
    """

    def __init__(self) -> None:
        self._device_offsets_ms: Dict[str, float] = {}

    def register_clock_reference(self, device_id: str, host_mono_ms: float, device_reported_ms: float, rtt_ms: float = 0.0) -> Dict[str, Any]:
        one_way_latency = max(0.0, rtt_ms / 2.0)
        offset_ms = round(host_mono_ms - (device_reported_ms + one_way_latency), 3)
        self._device_offsets_ms[device_id] = offset_ms
        return {
            "device_id": device_id,
            "clock_offset_ms": offset_ms,
            "estimated_one_way_latency_ms": round(one_way_latency, 3),
        }

    def correlate_obd_and_scope_events(
        self,
        obd_samples: List[Dict[str, Any]],
        scope_captures: List[Dict[str, Any]],
        max_window_ms: float = 1500.0,
    ) -> List[Dict[str, Any]]:
        """ Pairs OBD/CAN samples with concurrent Hantek 1008C / ESP32 oscilloscope bursts within max_window_ms."""
        correlations: List[Dict[str, Any]] = []
        for sc in scope_captures:
            sc_mono = float(sc.get("mono_ms", 0.0))
            best_sample = None
            best_delta = float("inf")
            for smp in obd_samples:
                smp_mono = float(smp.get("mono_ms", 0.0))
                delta = abs(sc_mono - smp_mono)
                if delta < best_delta:
                    best_delta = delta
                    best_sample = smp
            if best_sample is not None and best_delta <= max_window_ms:
                correlations.append(
                    {
                        "scope_device": sc.get("device", "Hantek_1008C"),
                        "obd_sample_no": best_sample.get("sample_no"),
                        "temporal_delta_ms": round(best_delta, 2),
                        "sync_quality": "HIGH_PRECISION" if best_delta < 100.0 else "CORRELATED_WINDOW",
                        "obd_values": best_sample.get("values", {}),
                        "scope_metrics_ch1": sc.get("metrics_ch1", {}),
                        "scope_metrics_ch2": sc.get("metrics_ch2", {}),
                    }
                )
        return correlations


class AdaptiveFlightRecorder:
    """
    Flight Recorder with:
    - Circular ring buffer (default 600 samples)
    - Adaptive acquisition rate & dynamic PID prioritization on transients
    - Automatic & manual event markers
    - Raw hex + metadata preservation in crash-safe .jsonl and SQLite
    - Session recovery and deterministic replay
    """

    def __init__(self, ring_capacity: int = 600, storage_dir: Optional[Path] = None) -> None:
        self.ring_capacity = ring_capacity
        self.storage_dir = storage_dir or (Path(DB_PATH).parent / "flight_logs")
        self.storage_dir.mkdir(parents=True, exist_ok=True)
        self._buffers: Dict[str, Deque[FlightSample]] = {}
        self._markers: Dict[str, List[FlightEventMarker]] = {}
        self._recordings_meta: Dict[str, Dict[str, Any]] = {}
        self.sync_engine = TemporalSyncEngine()
        self._schema_ready = False

    async def ensure_schema(self) -> None:
        if self._schema_ready:
            return
        try:
            async with aiosqlite.connect(DB_PATH) as db:
                await db.executescript(FLIGHT_SCHEMA_SQL)
                await db.commit()
            self._schema_ready = True
        except Exception as exc:
            logger.warning(f"[FlightRecorder] Schema init warning: {exc}")

    def evaluate_adaptive_rate(self, values: Dict[str, Any]) -> Dict[str, Any]:
        """
        Determines whether polling should switch from NORMAL_ADAPTIVE (500 ms, full profile)
        to FAST_TRANSIENT (100 ms, critical PIDs) and detects automatic event markers.
        """
        triggers: List[Tuple[str, str]] = []
        pedal = values.get("0149") or values.get("pedal_pct")
        map_kpa = values.get("010B") or values.get("map_kpa")
        baro_kpa = values.get("0133") or values.get("baro_kpa") or 91.0
        rpm = values.get("010C") or values.get("rpm")
        stft = values.get("0106") or values.get("stft")
        rail_bar = values.get("0123") or values.get("rail_bar")

        if pedal is not None and float(pedal) >= 60.0:
            triggers.append(
                (
                    "TORQUE_CUT_THRESHOLD_ZONE",
                    f"Pedal em {pedal}% (zona crítica >= 60% associada a monitoramento de torque Nível 2 DCM6.2V).",
                )
            )
        if map_kpa is not None and float(map_kpa) >= 255.0:
            triggers.append(
                (
                    "MAP_8BIT_255KPA_SATURATION",
                    "PID 010B atingiu o teto de 255 kPa (1 byte); priorizando leitura 16-bit 0170 e DID 2220BD.",
                )
            )
        if rpm is not None and float(rpm) > 2000 and map_kpa is not None:
            boost_rel = (float(map_kpa) - float(baro_kpa)) / 100.0
            if boost_rel <= 0.05:
                triggers.append(
                    (
                        "UNDERBOOST_UNDER_LOAD",
                        f"Motor a {rpm} RPM com boost relativo nulo ({boost_rel:.2f} bar).",
                    )
                )
        if stft is not None and abs(float(stft)) >= 20.0:
            triggers.append(
                (
                    "EXTREME_FUEL_TRIM_DEVIATION",
                    f"STFT atingiu {stft}% (saturação de correção de mistura).",
                )
            )
        if rail_bar is not None and float(rail_bar) < 12.0 and (rpm is None or float(rpm) > 500):
            triggers.append(
                (
                    "GDI_RAIL_LOW_PRESSURE_COLLAPSE",
                    f"Pressão do Rail em {rail_bar} bar (operação restrita à bomba elétrica de baixa pressão).",
                )
            )

        if triggers:
            return {
                "polling_mode": "FAST_TRANSIENT",
                "recommended_interval_ms": 100,
                "priority_pids": ["010C", "010B", "0170", "0123", "0149", "0106"],
                "triggers": triggers,
            }
        return {
            "polling_mode": "NORMAL_ADAPTIVE",
            "recommended_interval_ms": 500,
            "priority_pids": ["010C", "010D", "010B", "0133", "0110", "0123", "0149", "0105"],
            "triggers": [],
        }

    async def ingest_sample(
        self,
        session_id: str,
        values: Dict[str, Any],
        raw_hex_map: Optional[Dict[str, str]] = None,
        device_id: str = "vlinker_mc_plus_ble",
        protocol: str = "ISO_15765_4_CAN_11B_500K",
        profile: str = "turbo_diesel",
    ) -> Dict[str, Any]:
        await self.ensure_schema()
        buf = self._buffers.setdefault(session_id, deque(maxlen=self.ring_capacity))
        markers_list = self._markers.setdefault(session_id, [])
        sample_no = (buf[-1].sample_no + 1) if buf else 1
        now_iso = datetime.now(timezone.utc).isoformat()
        mono_ms = round(time.monotonic() * 1000.0, 2)

        adaptive = self.evaluate_adaptive_rate(values)
        derived: Dict[str, float] = {}
        if values.get("010B") is not None and values.get("0133") is not None:
            derived["boost_rel_bar"] = round((float(values["010B"]) - float(values["0133"])) / 100.0, 2)
        if values.get("010C") is not None and values.get("010D") is not None and float(values["010D"]) > 1.0:
            derived["rpm_per_kmh"] = round(float(values["010C"]) / float(values["010D"]), 2)

        active_marker_codes: List[str] = []
        for code, desc in adaptive["triggers"]:
            active_marker_codes.append(code)
            marker = FlightEventMarker(
                marker_id=f"mk-{uuid.uuid4().hex[:8]}",
                session_id=session_id,
                sample_no=sample_no,
                timestamp=now_iso,
                mono_ms=mono_ms,
                marker_type="AUTO_ANOMALY",
                code=code,
                description=desc,
                snapshot={"values": values, "derived": derived},
            )
            markers_list.append(marker)

        sample = FlightSample(
            sample_no=sample_no,
            session_id=session_id,
            timestamp=now_iso,
            mono_ms=mono_ms,
            device_id=device_id,
            protocol=protocol,
            polling_mode=adaptive["polling_mode"],
            interval_ms=adaptive["recommended_interval_ms"],
            values=values,
            raw_hex_map=raw_hex_map or {},
            derived=derived,
            active_markers=active_marker_codes,
        )
        buf.append(sample)

        # Durable append to session .jsonl for crash recovery (Path Traversal safe)
        jsonl_file = self._safe_session_jsonl(session_id)
        try:
            with open(jsonl_file, "a", encoding="utf-8") as f:
                f.write(json.dumps(sample.to_dict(), ensure_ascii=False) + "\n")
                f.flush()
                os.fsync(f.fileno())
        except Exception as exc:
            logger.error(f"[FlightRecorder] Disk append warning for {session_id}: {exc}")

        meta = self._recordings_meta.setdefault(
            session_id,
            {
                "recording_id": f"rec-{session_id}",
                "session_id": session_id,
                "profile": profile,
                "protocol": protocol,
                "status": "RECORDING",
                "jsonl_path": str(jsonl_file),
                "started_at": now_iso,
            },
        )
        meta["sample_count"] = sample_no
        meta["updated_at"] = now_iso

        try:
            async with aiosqlite.connect(DB_PATH) as db:
                await db.execute(
                    """
                    INSERT OR REPLACE INTO flight_recordings (
                        recording_id, session_id, profile, protocol, status,
                        sample_count, markers_json, metadata_json, jsonl_path, started_at, updated_at
                    ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
                    """,
                    (
                        meta["recording_id"],
                        session_id,
                        profile,
                        protocol,
                        meta["status"],
                        sample_no,
                        json.dumps([m.to_dict() for m in markers_list[-50:]], ensure_ascii=False),
                        json.dumps({"adaptive": adaptive}, ensure_ascii=False),
                        str(jsonl_file),
                        meta["started_at"],
                        now_iso,
                    ),
                )
                await db.commit()
        except Exception as exc:
            logger.warning(f"[FlightRecorder] SQLite update warning: {exc}")

        return {
            "sample": sample.to_dict(),
            "adaptive_control": adaptive,
            "buffer_occupancy": len(buf),
            "ring_capacity": self.ring_capacity,
            "total_markers": len(markers_list),
        }

    async def add_manual_marker(
        self,
        session_id: str,
        code: str,
        description: str,
        snapshot: Optional[Dict[str, Any]] = None,
    ) -> Dict[str, Any]:
        buf = self._buffers.get(session_id)
        sample_no = buf[-1].sample_no if buf else 0
        marker = FlightEventMarker(
            marker_id=f"mk-{uuid.uuid4().hex[:8]}",
            session_id=session_id,
            sample_no=sample_no,
            timestamp=datetime.now(timezone.utc).isoformat(),
            mono_ms=round(time.monotonic() * 1000.0, 2),
            marker_type="OPERATOR_MANUAL",
            code=code,
            description=description,
            snapshot=snapshot or {},
        )
        self._markers.setdefault(session_id, []).append(marker)
        return marker.to_dict()

    def _safe_session_jsonl(self, session_id: str) -> Path:
        import re
        safe_id = re.sub(r"[^A-Za-z0-9._-]", "_", str(session_id or "default")).strip("._") or "default"
        if ".." in safe_id or "/" in safe_id or "\\" in safe_id:
            safe_id = safe_id.replace("..", "_").replace("/", "_").replace("\\", "_")
        candidate = (self.storage_dir / f"flight_{safe_id}.jsonl").resolve()
        if candidate.parent != self.storage_dir.resolve():
            raise ValueError("session_id inválido (Path Traversal bloqueado).")
        return candidate

    async def recover_session(self, session_id: str) -> Dict[str, Any]:
        """Recovers raw samples and markers from durable .jsonl file after interruption or restart."""
        jsonl_file = self._safe_session_jsonl(session_id)
        if not jsonl_file.exists():
            return {"session_id": session_id, "recovered": False, "samples_recovered": 0}

        buf: Deque[FlightSample] = deque(maxlen=self.ring_capacity)
        recovered_markers: List[FlightEventMarker] = []
        count = 0
        with open(jsonl_file, "r", encoding="utf-8") as f:
            for line in f:
                line_s = line.strip()
                if not line_s:
                    continue
                try:
                    d = json.loads(line_s)
                    smp = FlightSample(
                        sample_no=int(d["sample_no"]),
                        session_id=d["session_id"],
                        timestamp=d["timestamp"],
                        mono_ms=float(d["mono_ms"]),
                        device_id=d.get("device_id", "unknown"),
                        protocol=d.get("protocol", "unknown"),
                        polling_mode=d.get("polling_mode", "NORMAL_ADAPTIVE"),
                        interval_ms=int(d.get("interval_ms", 500)),
                        values=d.get("values", {}),
                        raw_hex_map=d.get("raw_hex_map", {}),
                        derived=d.get("derived", {}),
                        active_markers=d.get("active_markers", []),
                    )
                    buf.append(smp)
                    count += 1
                    for m_code in smp.active_markers:
                        recovered_markers.append(
                            FlightEventMarker(
                                marker_id=f"rec-mk-{smp.sample_no}-{m_code[:6]}",
                                session_id=session_id,
                                sample_no=smp.sample_no,
                                timestamp=smp.timestamp,
                                mono_ms=smp.mono_ms,
                                marker_type="RECOVERED_MARKER",
                                code=m_code,
                                description=f"Recovered marker at sample #{smp.sample_no}",
                                snapshot={"values": smp.values, "derived": smp.derived},
                            )
                        )
                except Exception:
                    continue

        self._buffers[session_id] = buf
        if recovered_markers and session_id not in self._markers:
            self._markers[session_id] = recovered_markers

        return {
            "session_id": session_id,
            "recovered": True,
            "samples_recovered": count,
            "ring_buffer_loaded": len(buf),
            "markers_recovered": len(self._markers.get(session_id, [])),
        }

    async def get_replay_stream(
        self,
        session_id: str,
        start_sample: int = 1,
        end_sample: Optional[int] = None,
    ) -> Dict[str, Any]:
        if session_id not in self._buffers:
            await self.recover_session(session_id)
        buf = list(self._buffers.get(session_id, []))
        filtered = [
            s.to_dict()
            for s in buf
            if s.sample_no >= start_sample and (end_sample is None or s.sample_no <= end_sample)
        ]
        markers = [m.to_dict() for m in self._markers.get(session_id, [])]
        return {
            "session_id": session_id,
            "total_buffered_samples": len(buf),
            "returned_samples_count": len(filtered),
            "samples": filtered,
            "markers": markers,
        }


flight_recorder = AdaptiveFlightRecorder()
