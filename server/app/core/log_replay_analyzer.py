"""
log_replay_analyzer.py — Analisador & Replay de Logs Reais (DBScar VII + Flight Logs para Frotas)
Lê capturas reais de hardware (`evidence_logs/dbscar7_evidence_*.json`) e telemetria
de caixa-preta (`server/data/flight_logs/*.jsonl`), validando checksums 55 AA,
latências, falhas de autenticação cold-boot (67 04) e saúde preditiva para frotas.
"""

from __future__ import annotations

import json
from collections import Counter
from pathlib import Path
from typing import Any, Dict, List, Optional


REPO_ROOT = Path(__file__).resolve().parents[3]
_SERVER_DATA_DIR = Path(__file__).resolve().parents[2] / "data"
EVIDENCE_DIR = (
    REPO_ROOT / "evidence_logs"
    if (REPO_ROOT / "evidence_logs").exists()
    else _SERVER_DATA_DIR / "evidence_logs"
)
FLIGHT_DIR = _SERVER_DATA_DIR / "flight_logs"


def verify_launch_55aa_checksum(raw_hex: str) -> bool:
    """Valida frame Launch 55 AA <src> <dst> <len_hi> <len_lo> <counter> <payload...> <xor>."""
    parts = [p for p in (raw_hex or "").strip().split() if p]
    if len(parts) < 8:
        return False
    try:
        data = [int(p, 16) for p in parts]
    except ValueError:
        return False
    if data[0] != 0x55 or data[1] != 0xAA:
        return False
    xor_val = 0
    for b in data[2:-1]:
        xor_val ^= b
    return xor_val == data[-1]


def analyze_dbscar_evidence(file_path: Path) -> Dict[str, Any]:
    with open(file_path, "r", encoding="utf-8") as f:
        doc = json.load(f)

    records = doc.get("records", [])
    latencies = [float(r["latency_ms"]) for r in records if isinstance(r.get("latency_ms"), (int, float))]
    positive = sum(1 for r in records if r.get("result") == "POSITIVE_RESPONSE")
    errors = [r.get("result") for r in records if r.get("result") != "POSITIVE_RESPONSE"]

    frame_checks = 0
    frame_valid = 0
    for r in records:
        for key in ("command_hex", "response_hex"):
            hx = r.get(key)
            if hx:
                frame_checks += 1
                if verify_launch_55aa_checksum(hx):
                    frame_valid += 1

    cold_boot_6704 = any(e == "VCI_ERROR_6704" for e in errors)
    recommendations: List[str] = []
    if cold_boot_6704:
        recommendations.append(
            "VCI em cold-boot (67 04): inicializar sessão breve no app Launch com +12V no OBD-II antes de assumir via USB/BLE."
        )
    if frame_checks > 0 and frame_valid == frame_checks:
        recommendations.append("Integridade de protocolo 55 AA 100% validada (XOR checksum OK em todos os frames).")

    return {
        "file": file_path.name,
        "device": doc.get("device", "Unknown"),
        "port": doc.get("port", ""),
        "serial_number": doc.get("adapter_info", {}).get("serial_number", ""),
        "firmware": doc.get("firmware_info", {}).get("firmware", ""),
        "total_records": len(records),
        "positive_responses": positive,
        "error_codes": errors,
        "cold_boot_6704_detected": cold_boot_6704,
        "frames_checked": frame_checks,
        "frames_checksum_valid": frame_valid,
        "avg_latency_ms": round(sum(latencies) / len(latencies), 2) if latencies else 0.0,
        "max_latency_ms": round(max(latencies), 2) if latencies else 0.0,
        "recommendations": recommendations,
    }


def analyze_flight_log_for_fleet(file_path: Path) -> Dict[str, Any]:
    samples: List[Dict[str, Any]] = []
    with open(file_path, "r", encoding="utf-8") as f:
        for line in f:
            line = line.strip()
            if not line:
                continue
            try:
                samples.append(json.loads(line))
            except json.JSONDecodeError:
                continue

    if not samples:
        return {"file": file_path.name, "total_samples": 0, "health_score": 100, "severity": "SAUDAVEL"}

    markers = Counter()
    max_rpm = 0.0
    max_speed = 0.0
    min_boost = 999.0
    max_boost = -999.0
    protocols = set()
    devices = set()

    for s in samples:
        protocols.add(s.get("protocol", ""))
        devices.add(s.get("device_id", ""))
        vals = s.get("values", {})
        if "010C" in vals:
            max_rpm = max(max_rpm, float(vals["010C"]))
        if "010D" in vals:
            max_speed = max(max_speed, float(vals["010D"]))
        derived = s.get("derived", {})
        if "boost_rel_bar" in derived:
            b = float(derived["boost_rel_bar"])
            min_boost = min(min_boost, b)
            max_boost = max(max_boost, b)
        for m in s.get("active_markers", []):
            markers[m] += 1

    # Saúde de frota determinística baseada nos marcadores críticos/preventivos observados
    penalty = 0
    if markers.get("UNDERBOOST_UNDER_LOAD", 0) > 0:
        penalty += 25
    if markers.get("TORQUE_CUT_THRESHOLD_ZONE", 0) > 0:
        penalty += 20
    if markers.get("OVERHEAT_CRITICAL", 0) > 0:
        penalty += 50

    health_score = max(0, 100 - penalty)
    if health_score < 50:
        severity = "CRITICO_PARADA"
    elif health_score < 85:
        severity = "PREVENTIVA"
    else:
        severity = "SAUDAVEL"

    fleet_actions: List[str] = []
    if markers.get("UNDERBOOST_UNDER_LOAD", 0) > 0:
        fleet_actions.append("Agendar inspeção de turbo/admissão/atuador VGT (UNDERBOOST_UNDER_LOAD recorrente).")
    if markers.get("TORQUE_CUT_THRESHOLD_ZONE", 0) > 0:
        fleet_actions.append("Verificar estratégia de proteção de torque e vazamento de sobrealimentação.")
    if not fleet_actions:
        fleet_actions.append("Nenhuma anomalia mecânica detectada no replay de voo.")

    return {
        "file": file_path.name,
        "session_id": samples[0].get("session_id", ""),
        "devices": sorted(d for d in devices if d),
        "protocols": sorted(p for p in protocols if p),
        "total_samples": len(samples),
        "max_rpm": round(max_rpm, 1),
        "max_speed_kmh": round(max_speed, 1),
        "boost_bar_range": [round(min_boost, 2), round(max_boost, 2)] if min_boost <= max_boost else None,
        "active_markers": dict(markers),
        "health_score": health_score,
        "severity": severity,
        "fleet_actions": fleet_actions,
    }


def get_replay_summary(
    evidence_dir: Optional[Path] = None,
    flight_dir: Optional[Path] = None,
) -> Dict[str, Any]:
    e_dir = Path(evidence_dir) if evidence_dir else EVIDENCE_DIR
    f_dir = Path(flight_dir) if flight_dir else FLIGHT_DIR

    dbscar_reports = [
        analyze_dbscar_evidence(p)
        for p in sorted(e_dir.glob("dbscar7_evidence_*.json"))
    ] if e_dir.exists() else []

    flight_reports = [
        analyze_flight_log_for_fleet(p)
        for p in sorted(f_dir.glob("*.jsonl"))
    ] if f_dir.exists() else []

    return {
        "dbscar_evidence_count": len(dbscar_reports),
        "dbscar_reports": dbscar_reports,
        "flight_logs_count": len(flight_reports),
        "flight_reports": flight_reports,
    }
