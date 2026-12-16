"""
self_learning.py — Controlled Self-Learning & Knowledge Promotion Engine
Cycle: Experience -> Extraction -> Comparison -> Validation -> Versioning -> Promotion.
Strictly prevents unvalidated internet or single-vehicle observations from contaminating
the VERIFIED Automotive Knowledge Core.
"""

from __future__ import annotations

from datetime import datetime, timezone
import hashlib
import json
import logging
import uuid
from typing import Any, Dict, List, Optional

from app.core.knowledge_core import knowledge_core
from app.core.observability import observability

logger = logging.getLogger("cardiag.core.self_learning")

SELF_LEARNING_SCHEMA_SQL = """
CREATE TABLE IF NOT EXISTS knowledge_candidates (
    candidate_id TEXT PRIMARY KEY,
    vehicle TEXT NOT NULL,
    ecu TEXT NOT NULL,
    sw_version TEXT DEFAULT '',
    hardware TEXT NOT NULL,
    firmware TEXT DEFAULT '',
    protocol TEXT NOT NULL,
    obd_pin INTEGER DEFAULT 7,
    command TEXT NOT NULL,
    raw_response TEXT NOT NULL,
    decoded_value TEXT DEFAULT '',
    source TEXT NOT NULL,
    source_type TEXT NOT NULL,  -- VEHICLE_OBSERVED | BENCH_VERIFIED | WEB_RESEARCH
    evidence_hash TEXT NOT NULL,
    validation_status TEXT NOT NULL DEFAULT 'EXPERIMENTAL',
    version INTEGER NOT NULL DEFAULT 1,
    created_at TEXT NOT NULL,
    updated_at TEXT NOT NULL
);

CREATE TABLE IF NOT EXISTS knowledge_history (
    history_id TEXT PRIMARY KEY,
    entity_type TEXT NOT NULL,
    entity_id TEXT NOT NULL,
    version INTEGER NOT NULL,
    previous_data_json TEXT NOT NULL,
    new_data_json TEXT NOT NULL,
    change_reason TEXT NOT NULL,
    changed_by TEXT NOT NULL,
    changed_at TEXT NOT NULL
);
"""


class SelfLearningEngine:
    """
    Manages candidate discoveries, comparison with existing knowledge,
    compatibility validation, versioned corrections, and safe promotion.
    """

    def __init__(self) -> None:
        self._ensure_schema()

    def _ensure_schema(self) -> None:
        with knowledge_core._connect() as conn:
            conn.executescript(SELF_LEARNING_SCHEMA_SQL)
            conn.commit()

    def record_candidate(
        self,
        vehicle: str,
        ecu: str,
        hardware: str,
        protocol: str,
        command: str,
        raw_response: str,
        decoded_value: str = "",
        sw_version: str = "",
        firmware: str = "",
        obd_pin: int = 7,
        source: str = "field_session",
        source_type: str = "VEHICLE_OBSERVED",
        session_id: str = "default",
    ) -> Dict[str, Any]:
        """Records a new candidate discovery strictly in EXPERIMENTAL status (never auto-VERIFIED)."""
        now = datetime.now(timezone.utc).isoformat()
        cid = f"CAND-{uuid.uuid4().hex[:10].upper()}"
        ev_payload = f"{vehicle}|{ecu}|{sw_version}|{protocol}|{command}|{raw_response}|{now}"
        ev_hash = hashlib.sha256(ev_payload.encode("utf-8")).hexdigest()[:24]

        rec = {
            "candidate_id": cid,
            "vehicle": vehicle,
            "ecu": ecu,
            "sw_version": sw_version,
            "hardware": hardware,
            "firmware": firmware,
            "protocol": protocol,
            "obd_pin": obd_pin,
            "command": command.strip().upper(),
            "raw_response": raw_response.strip().upper(),
            "decoded_value": decoded_value,
            "source": source,
            "source_type": source_type,
            "evidence_hash": ev_hash,
            "validation_status": "EXPERIMENTAL",
            "version": 1,
            "created_at": now,
            "updated_at": now,
        }
        with knowledge_core._connect() as conn:
            conn.execute(
                "INSERT INTO knowledge_candidates VALUES (?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?)",
                tuple(rec.values()),
            )
            conn.commit()
        observability.record_knowledge_update(session_id, {"action": "CANDIDATE_RECORDED", "candidate_id": cid, "status": "EXPERIMENTAL"})
        return rec

    def compare_candidate(self, candidate_id: str) -> Dict[str, Any]:
        """Compares a candidate against existing Knowledge Core parameters/ECUs without promoting."""
        with knowledge_core._connect() as conn:
            row = conn.execute("SELECT * FROM knowledge_candidates WHERE candidate_id=?", (candidate_id,)).fetchone()
        if not row:
            return {"ok": False, "error": f"Candidato '{candidate_id}' não encontrado."}
        cand = dict(row)
        existing_params = knowledge_core.query_parameters(identifier=cand["command"])
        existing_ecus = knowledge_core.query_ecus(ecu_name=cand["ecu"])
        return {
            "ok": True,
            "candidate": cand,
            "matching_parameters": existing_params.get("parameters", []),
            "matching_ecus": existing_ecus.get("ecus", []),
            "is_novel_parameter": existing_params.get("count", 0) == 0,
        }

    def validate_and_promote(
        self,
        candidate_id: str,
        reviewer: str = "engineer",
        regression_passed: bool = False,
        reject: bool = False,
        correction_reason: str = "",
        session_id: str = "default",
    ) -> Dict[str, Any]:
        """
        Promotes a candidate ONLY if:
        1. Not WEB_RESEARCH alone (external internet info cannot become VERIFIED without hardware/vehicle evidence).
        2. Vehicle, ECU, and protocol compatibility are present.
        3. Regression check passed (`regression_passed=True`).
        Preserves full version history when correcting existing knowledge.
        """
        with knowledge_core._connect() as conn:
            row = conn.execute("SELECT * FROM knowledge_candidates WHERE candidate_id=?", (candidate_id,)).fetchone()
            if not row:
                return {"ok": False, "error": f"Candidato '{candidate_id}' não encontrado."}
            cand = dict(row)
            now = datetime.now(timezone.utc).isoformat()

            if reject:
                conn.execute(
                    "UPDATE knowledge_candidates SET validation_status='REJECTED', updated_at=? WHERE candidate_id=?",
                    (now, candidate_id),
                )
                conn.commit()
                return {"ok": True, "candidate_id": candidate_id, "validation_status": "REJECTED"}

            if cand["source_type"] == "WEB_RESEARCH":
                return {
                    "ok": False,
                    "error": "PROMOTION_BLOCKED: Descoberta apenas de pesquisa web não pode ser promovida para VERIFIED sem evidência em bancada/veículo.",
                }
            if not regression_passed:
                return {
                    "ok": False,
                    "error": "PROMOTION_BLOCKED: Teste de regressão obrigatório não aprovado (`regression_passed=True`).",
                }
            if not cand["vehicle"] or not cand["ecu"] or not cand["protocol"]:
                return {
                    "ok": False,
                    "error": "PROMOTION_BLOCKED: Compatibilidade de veículo, ECU e protocolo é obrigatória.",
                }

            param_id = f"PARAM:LEARNED:{cand['ecu'].replace(' ', '_')}:{cand['command'].replace(' ', '')}"
            prev_row = conn.execute("SELECT * FROM parameters WHERE param_id=?", (param_id,)).fetchone()
            prev_json = json.dumps(dict(prev_row), ensure_ascii=False) if prev_row else "{}"
            new_version = (cand["version"] + 1) if prev_row else cand["version"]

            conn.execute(
                """INSERT OR REPLACE INTO parameters VALUES (?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?)""",
                (
                    param_id, cand["command"], "LEARNED_PARAM", cand["command"][:2], cand["ecu"],
                    cand["protocol"], cand["decoded_value"], "", None, None, "hex/decoded", "big", None,
                    f"SW={cand['sw_version'] or 'N/I'} | Pino {cand['obd_pin']}", cand["raw_response"],
                    f"Validado apenas para {cand['vehicle']} / {cand['ecu']}",
                    json.dumps([cand["vehicle"]], ensure_ascii=False),
                    f"{cand['source']}:{cand['evidence_hash']}", "VERIFIED",
                ),
            )
            conn.execute(
                "INSERT INTO knowledge_history VALUES (?,?,?,?,?,?,?,?,?)",
                (
                    f"HIST-{uuid.uuid4().hex[:10].upper()}", "PARAMETER", param_id, new_version,
                    prev_json, json.dumps(cand, ensure_ascii=False),
                    correction_reason or "Promoção validada via SelfLearningEngine", reviewer, now,
                ),
            )
            conn.execute(
                "UPDATE knowledge_candidates SET validation_status='VERIFIED', version=?, updated_at=? WHERE candidate_id=?",
                (new_version, now, candidate_id),
            )
            conn.commit()

        knowledge_core._cache.clear()
        observability.record_knowledge_update(session_id, {"action": "PROMOTED_VERIFIED", "param_id": param_id, "version": new_version})
        return {"ok": True, "candidate_id": candidate_id, "param_id": param_id, "validation_status": "VERIFIED", "version": new_version}

    def list_candidates(self, status: Optional[str] = None) -> List[Dict[str, Any]]:
        with knowledge_core._connect() as conn:
            if status:
                rows = conn.execute("SELECT * FROM knowledge_candidates WHERE validation_status=? ORDER BY created_at DESC", (status,)).fetchall()
            else:
                rows = conn.execute("SELECT * FROM knowledge_candidates ORDER BY created_at DESC").fetchall()
            return [dict(r) for r in rows]

    def get_history(self, entity_id: Optional[str] = None) -> List[Dict[str, Any]]:
        with knowledge_core._connect() as conn:
            if entity_id:
                rows = conn.execute("SELECT * FROM knowledge_history WHERE entity_id=? ORDER BY version DESC", (entity_id,)).fetchall()
            else:
                rows = conn.execute("SELECT * FROM knowledge_history ORDER BY changed_at DESC").fetchall()
            return [dict(r) for r in rows]


self_learning_engine = SelfLearningEngine()
