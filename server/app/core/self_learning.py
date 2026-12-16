"""
self_learning.py — Governance-Hardened Self-Learning & Knowledge Promotion Engine
Cycle: Experience -> Extraction -> Comparison -> Internal Regression -> Validation -> Versioning -> Promotion.
- Never trusts client-supplied `regression_passed=True` or arbitrary `reviewer`.
- Executes internal regression checks and records execution_id, timestamp, code/KB versions, and per-test results.
- Distinguishes origins: PHYSICAL_OBSERVATION, OFFICIAL_DOCUMENTATION, INTERNAL_VALIDATION,
  EXPERIMENTAL, EXTERNAL_REFERENCE, SIMULATED, USER_REPORTED.
- Enforces thread-safe + SQLite BEGIN IMMEDIATE concurrency control.
- Maintains SHA-256 hash-chained evidence & history for tamper detection.
"""

from __future__ import annotations

from datetime import datetime, timezone
import hashlib
import json
import logging
import re
import threading
import uuid
from typing import Any, Dict, List, Optional

from app.config import SYSTEM_VERSION
from app.core.device_manager import safety_guard
from app.core.knowledge_core import knowledge_core
from app.core.observability import observability

logger = logging.getLogger("cardiag.core.self_learning")

VALID_SOURCE_TYPES = {
    "PHYSICAL_OBSERVATION",
    "OFFICIAL_DOCUMENTATION",
    "INTERNAL_VALIDATION",
    "EXPERIMENTAL",
    "EXTERNAL_REFERENCE",
    "SIMULATED",
    "USER_REPORTED",
}

NON_PROMOTABLE_TO_VERIFIED = {"SIMULATED", "USER_REPORTED", "EXTERNAL_REFERENCE", "EXPERIMENTAL"}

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
    source_type TEXT NOT NULL,
    prev_hash TEXT NOT NULL DEFAULT 'GENESIS',
    evidence_hash TEXT NOT NULL,
    validation_status TEXT NOT NULL DEFAULT 'EXPERIMENTAL',
    version INTEGER NOT NULL DEFAULT 1,
    created_at TEXT NOT NULL,
    updated_at TEXT NOT NULL
);

CREATE TABLE IF NOT EXISTS regression_runs (
    execution_id TEXT PRIMARY KEY,
    candidate_id TEXT NOT NULL,
    executed_at TEXT NOT NULL,
    code_version TEXT NOT NULL,
    kb_version TEXT NOT NULL,
    tests_executed_json TEXT NOT NULL,
    overall_passed INTEGER NOT NULL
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
    prev_hash TEXT NOT NULL DEFAULT 'GENESIS',
    entry_hash TEXT NOT NULL DEFAULT '',
    changed_at TEXT NOT NULL
);
"""


class SelfLearningEngine:
    """Governance-hardened Self-Learning Engine."""

    def __init__(self) -> None:
        self._lock = threading.Lock()
        self._ensure_schema()

    def _ensure_schema(self) -> None:
        conn = knowledge_core._connect()
        try:
            # Migrate old schema if prev_hash missing on existing DB
            cols = {r[1] for r in conn.execute("PRAGMA table_info(knowledge_candidates)").fetchall()} if self._table_exists(conn, "knowledge_candidates") else set()
            conn.executescript(SELF_LEARNING_SCHEMA_SQL)
            if cols and "prev_hash" not in cols:
                conn.execute("ALTER TABLE knowledge_candidates ADD COLUMN prev_hash TEXT NOT NULL DEFAULT 'GENESIS'")
            hcols = {r[1] for r in conn.execute("PRAGMA table_info(knowledge_history)").fetchall()} if self._table_exists(conn, "knowledge_history") else set()
            if hcols and "prev_hash" not in hcols:
                conn.execute("ALTER TABLE knowledge_history ADD COLUMN prev_hash TEXT NOT NULL DEFAULT 'GENESIS'")
            if hcols and "entry_hash" not in hcols:
                conn.execute("ALTER TABLE knowledge_history ADD COLUMN entry_hash TEXT NOT NULL DEFAULT ''")
            conn.commit()
        finally:
            conn.close()

    @staticmethod
    def _table_exists(conn: Any, name: str) -> bool:
        return conn.execute("SELECT 1 FROM sqlite_master WHERE type='table' AND name=?", (name,)).fetchone() is not None

    @staticmethod
    def _compute_evidence_hash(cand: Dict[str, Any], prev_hash: str) -> str:
        payload = json.dumps(
            {
                "vehicle": cand["vehicle"],
                "ecu": cand["ecu"],
                "sw_version": cand["sw_version"],
                "hardware": cand["hardware"],
                "protocol": cand["protocol"],
                "obd_pin": cand["obd_pin"],
                "command": cand["command"],
                "raw_response": cand["raw_response"],
                "decoded_value": cand["decoded_value"],
                "source": cand["source"],
                "source_type": cand["source_type"],
                "prev_hash": prev_hash,
            },
            sort_keys=True,
        )
        return hashlib.sha256(payload.encode("utf-8")).hexdigest()[:32]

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
        source_type: str = "PHYSICAL_OBSERVATION",
        session_id: str = "default",
    ) -> Dict[str, Any]:
        st = source_type.strip().upper()
        if st not in VALID_SOURCE_TYPES:
            raise ValueError(f"source_type inválido '{source_type}'. Permitidos: {sorted(VALID_SOURCE_TYPES)}")

        now = datetime.now(timezone.utc).isoformat()
        cid = f"CAND-{uuid.uuid4().hex[:10].upper()}"
        rec: Dict[str, Any] = {
            "candidate_id": cid,
            "vehicle": vehicle.strip(),
            "ecu": ecu.strip(),
            "sw_version": sw_version.strip(),
            "hardware": hardware.strip(),
            "firmware": firmware.strip(),
            "protocol": protocol.strip(),
            "obd_pin": int(obd_pin),
            "command": command.strip().upper(),
            "raw_response": raw_response.strip().upper(),
            "decoded_value": decoded_value.strip(),
            "source": source.strip(),
            "source_type": st,
            "prev_hash": "GENESIS",
            "evidence_hash": "",
            "validation_status": "EXPERIMENTAL",
            "version": 1,
            "created_at": now,
            "updated_at": now,
        }

        with self._lock:
            conn = knowledge_core._connect()
            try:
                last = conn.execute("SELECT evidence_hash FROM knowledge_candidates ORDER BY created_at DESC LIMIT 1").fetchone()
                prev_hash = last["evidence_hash"] if last else "GENESIS"
                rec["prev_hash"] = prev_hash
                rec["evidence_hash"] = self._compute_evidence_hash(rec, prev_hash)
                conn.execute(
                    """
                    INSERT INTO knowledge_candidates (
                        candidate_id, vehicle, ecu, sw_version, hardware, firmware,
                        protocol, obd_pin, command, raw_response, decoded_value,
                        source, source_type, prev_hash, evidence_hash,
                        validation_status, version, created_at, updated_at
                    ) VALUES (?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?)
                    """,
                    (
                        rec["candidate_id"], rec["vehicle"], rec["ecu"], rec["sw_version"],
                        rec["hardware"], rec["firmware"], rec["protocol"], rec["obd_pin"],
                        rec["command"], rec["raw_response"], rec["decoded_value"],
                        rec["source"], rec["source_type"], rec["prev_hash"],
                        rec["evidence_hash"], rec["validation_status"], rec["version"],
                        rec["created_at"], rec["updated_at"],
                    ),
                )
                conn.commit()
            finally:
                conn.close()

        observability.record_knowledge_update(
            session_id,
            {"action": "CANDIDATE_RECORDED", "candidate_id": cid, "source_type": st, "status": "EXPERIMENTAL"},
        )
        return rec

    def verify_candidate_integrity(self, candidate_id: str, conn: Any = None) -> Dict[str, Any]:
        own_conn = conn is None
        if own_conn:
            conn = knowledge_core._connect()
        try:
            row = conn.execute("SELECT * FROM knowledge_candidates WHERE candidate_id=?", (candidate_id,)).fetchone()
        finally:
            if own_conn:
                conn.close()
        if not row:
            return {"ok": False, "tampered": True, "error": "Candidato não encontrado."}
        cand = dict(row)
        expected = self._compute_evidence_hash(cand, cand["prev_hash"])
        valid = expected == cand["evidence_hash"]
        return {"ok": valid, "tampered": not valid, "expected_hash": expected, "stored_hash": cand["evidence_hash"]}

    def _run_internal_regression(self, cand: Dict[str, Any], conn: Any = None) -> Dict[str, Any]:
        """Executes internal deterministic regression checks on the candidate (never trusts caller)."""
        tests: List[Dict[str, Any]] = []

        # T1: Integrity hash check
        integ = self.verify_candidate_integrity(cand["candidate_id"], conn=conn)
        tests.append({"test": "evidence_hash_integrity", "passed": integ["ok"], "detail": integ})

        # T2: Provenance & non-simulated origin check
        origin_ok = cand["source_type"] in ("PHYSICAL_OBSERVATION", "OFFICIAL_DOCUMENTATION", "INTERNAL_VALIDATION") and bool(cand["source"])
        tests.append({"test": "origin_provenance_check", "passed": origin_ok, "source_type": cand["source_type"]})

        # T3: Compatibility fields present (vehicle, ecu, protocol)
        compat_ok = bool(cand["vehicle"] and cand["ecu"] and cand["protocol"])
        tests.append({"test": "vehicle_ecu_protocol_compatibility", "passed": compat_ok})

        # T4: Hex command & raw response plausibility
        hex_ok = bool(re.match(r"^[0-9A-F\s]+$", cand["command"])) and bool(cand["raw_response"]) and "NO DATA" not in cand["raw_response"] and "ERROR" not in cand["raw_response"]
        tests.append({"test": "command_response_plausibility", "passed": hex_ok})

        # T5: Safety guard check (non-destructive)
        safe_ok, safe_reason = safety_guard.validate_command_safety(cand["command"], protocol=cand["protocol"], context="SELF_LEARNING_REGRESSION")
        tests.append({"test": "safety_policy_check", "passed": safe_ok, "reason": safe_reason})

        overall = all(t["passed"] for t in tests)
        exec_id = f"REG-{uuid.uuid4().hex[:10].upper()}"
        now = datetime.now(timezone.utc).isoformat()
        kb_ver = "3.0.0"

        own_conn = conn is None
        if own_conn:
            conn = knowledge_core._connect()
        try:
            conn.execute(
                "INSERT INTO regression_runs VALUES (?,?,?,?,?,?,?)",
                (exec_id, cand["candidate_id"], now, SYSTEM_VERSION, kb_ver, json.dumps(tests, ensure_ascii=False), int(overall)),
            )
            if own_conn:
                conn.commit()
        finally:
            if own_conn:
                conn.close()

        return {
            "execution_id": exec_id,
            "executed_at": now,
            "code_version": SYSTEM_VERSION,
            "kb_version": kb_ver,
            "tests_executed": tests,
            "overall_passed": overall,
        }

    def compare_candidate(self, candidate_id: str) -> Dict[str, Any]:
        conn = knowledge_core._connect()
        try:
            row = conn.execute("SELECT * FROM knowledge_candidates WHERE candidate_id=?", (candidate_id,)).fetchone()
        finally:
            conn.close()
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

    def reject_candidate(self, candidate_id: str, reason: str, authenticated_user: str, session_id: str = "default") -> Dict[str, Any]:
        if not authenticated_user:
            return {"ok": False, "error": "AUTHORIZATION_REQUIRED: Identidade autenticada obrigatória."}
        with self._lock:
            conn = knowledge_core._connect()
            try:
                conn.execute("BEGIN IMMEDIATE")
                row = conn.execute("SELECT * FROM knowledge_candidates WHERE candidate_id=?", (candidate_id,)).fetchone()
                if not row:
                    conn.rollback()
                    return {"ok": False, "error": f"Candidato '{candidate_id}' não encontrado."}
                now = datetime.now(timezone.utc).isoformat()
                conn.execute(
                    "UPDATE knowledge_candidates SET validation_status='REJECTED', updated_at=? WHERE candidate_id=?",
                    (now, candidate_id),
                )
                self._append_history(conn, "CANDIDATE", candidate_id, row["version"], dict(row), {"validation_status": "REJECTED"}, reason or "Rejeitado", authenticated_user, now)
                conn.commit()
            finally:
                conn.close()
        observability.record_knowledge_update(session_id, {"action": "CANDIDATE_REJECTED", "candidate_id": candidate_id})
        return {"ok": True, "candidate_id": candidate_id, "validation_status": "REJECTED"}

    def reopen_rejected_candidate(self, candidate_id: str, justification: str, authenticated_user: str) -> Dict[str, Any]:
        if not authenticated_user or not justification.strip():
            return {"ok": False, "error": "Justificativa formal e usuário autenticado obrigatórios para reabrir candidato rejeitado."}
        with self._lock:
            conn = knowledge_core._connect()
            try:
                conn.execute("BEGIN IMMEDIATE")
                row = conn.execute("SELECT * FROM knowledge_candidates WHERE candidate_id=?", (candidate_id,)).fetchone()
                if not row:
                    conn.rollback()
                    return {"ok": False, "error": f"Candidato '{candidate_id}' não encontrado."}
                if row["validation_status"] != "REJECTED":
                    conn.rollback()
                    return {"ok": False, "error": "Apenas candidatos REJECTED podem ser reabertos."}
                new_ver = int(row["version"]) + 1
                now = datetime.now(timezone.utc).isoformat()
                conn.execute(
                    "UPDATE knowledge_candidates SET validation_status='EXPERIMENTAL', version=?, updated_at=? WHERE candidate_id=?",
                    (new_ver, now, candidate_id),
                )
                self._append_history(conn, "CANDIDATE", candidate_id, new_ver, dict(row), {"validation_status": "EXPERIMENTAL", "version": new_ver}, justification, authenticated_user, now)
                conn.commit()
            finally:
                conn.close()
        return {"ok": True, "candidate_id": candidate_id, "validation_status": "EXPERIMENTAL", "version": new_ver}

    def validate_and_promote(
        self,
        candidate_id: str,
        authenticated_user: str = "",
        correction_reason: str = "",
        session_id: str = "default",
    ) -> Dict[str, Any]:
        """
        Executes internal regression and promotes ONLY if:
        1. `authenticated_user` is provided (authenticated identity, never anonymous).
        2. Candidate is NOT `REJECTED` and NOT already `VERIFIED`.
        3. `source_type` is NOT in NON_PROMOTABLE_TO_VERIFIED (SIMULATED, USER_REPORTED, EXTERNAL_REFERENCE, EXPERIMENTAL).
        4. Internal regression suite passes 100% (including evidence hash integrity).
        """
        if not authenticated_user or not authenticated_user.strip():
            return {"ok": False, "error": "AUTHORIZATION_REQUIRED: Identidade autenticada obrigatória para promoção."}

        with self._lock:
            conn = knowledge_core._connect()
            try:
                conn.execute("BEGIN IMMEDIATE")
                row = conn.execute("SELECT * FROM knowledge_candidates WHERE candidate_id=?", (candidate_id,)).fetchone()
                if not row:
                    conn.rollback()
                    return {"ok": False, "error": f"Candidato '{candidate_id}' não encontrado."}
                cand = dict(row)

                if cand["validation_status"] == "REJECTED":
                    conn.rollback()
                    return {
                        "ok": False,
                        "error": "PROMOTION_BLOCKED: Candidato REJECTED não pode ser promovido sem revisão formal (`reopen_rejected_candidate`).",
                    }
                if cand["validation_status"] == "VERIFIED":
                    conn.rollback()
                    return {"ok": False, "error": "PROMOTION_BLOCKED: Candidato já promovido para VERIFIED."}

                if cand["source_type"] in NON_PROMOTABLE_TO_VERIFIED:
                    conn.rollback()
                    return {
                        "ok": False,
                        "error": f"PROMOTION_BLOCKED: Origem '{cand['source_type']}' não pode ser promovida para VERIFIED.",
                    }

                reg = self._run_internal_regression(cand, conn=conn)
                if not reg["overall_passed"]:
                    conn.commit()  # Persist the failed regression_runs audit record!
                    return {
                        "ok": False,
                        "error": "PROMOTION_BLOCKED: Regressão interna falhou.",
                        "regression": reg,
                    }

                now = datetime.now(timezone.utc).isoformat()
                param_id = f"PARAM:LEARNED:{cand['ecu'].replace(' ', '_')}:{cand['command'].replace(' ', '')}"
                prev_row = conn.execute("SELECT * FROM parameters WHERE param_id=?", (param_id,)).fetchone()
                prev_dict = dict(prev_row) if prev_row else {}
                new_version = (int(cand["version"]) + 1) if prev_row else int(cand["version"])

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
                self._append_history(
                    conn,
                    "PARAMETER",
                    param_id,
                    new_version,
                    prev_dict,
                    cand,
                    correction_reason or f"Promoção validada (exec={reg['execution_id']})",
                    authenticated_user,
                    now,
                )
                conn.execute(
                    "UPDATE knowledge_candidates SET validation_status='VERIFIED', version=?, updated_at=? WHERE candidate_id=?",
                    (new_version, now, candidate_id),
                )
                conn.commit()
            finally:
                conn.close()

        knowledge_core._cache.clear()
        observability.record_knowledge_update(
            session_id,
            {"action": "PROMOTED_VERIFIED", "param_id": param_id, "version": new_version, "execution_id": reg["execution_id"]},
        )
        return {
            "ok": True,
            "candidate_id": candidate_id,
            "param_id": param_id,
            "validation_status": "VERIFIED",
            "version": new_version,
            "regression": reg,
        }

    @staticmethod
    def _append_history(
        conn: Any,
        entity_type: str,
        entity_id: str,
        version: int,
        prev_data: Dict[str, Any],
        new_data: Dict[str, Any],
        reason: str,
        changed_by: str,
        changed_at: str,
    ) -> None:
        last_h = conn.execute("SELECT entry_hash FROM knowledge_history ORDER BY changed_at DESC LIMIT 1").fetchone()
        prev_h = last_h["entry_hash"] if last_h and last_h["entry_hash"] else "GENESIS"
        prev_json = json.dumps(prev_data, ensure_ascii=False)
        new_json = json.dumps(new_data, ensure_ascii=False)
        entry_hash = hashlib.sha256(f"{entity_type}|{entity_id}|{version}|{prev_json}|{new_json}|{reason}|{changed_by}|{prev_h}".encode("utf-8")).hexdigest()[:32]
        conn.execute(
            """
            INSERT INTO knowledge_history (
                history_id, entity_type, entity_id, version,
                previous_data_json, new_data_json, change_reason, changed_by,
                prev_hash, entry_hash, changed_at
            ) VALUES (?,?,?,?,?,?,?,?,?,?,?)
            """,
            (
                f"HIST-{uuid.uuid4().hex[:10].upper()}",
                entity_type,
                entity_id,
                version,
                prev_json,
                new_json,
                reason,
                changed_by,
                prev_h,
                entry_hash,
                changed_at,
            ),
        )

    def list_candidates(self, status: Optional[str] = None) -> List[Dict[str, Any]]:
        conn = knowledge_core._connect()
        try:
            if status:
                rows = conn.execute("SELECT * FROM knowledge_candidates WHERE validation_status=? ORDER BY created_at DESC", (status,)).fetchall()
            else:
                rows = conn.execute("SELECT * FROM knowledge_candidates ORDER BY created_at DESC").fetchall()
            return [dict(r) for r in rows]
        finally:
            conn.close()

    def get_history(self, entity_id: Optional[str] = None) -> List[Dict[str, Any]]:
        conn = knowledge_core._connect()
        try:
            if entity_id:
                rows = conn.execute("SELECT * FROM knowledge_history WHERE entity_id=? ORDER BY version DESC", (entity_id,)).fetchall()
            else:
                rows = conn.execute("SELECT * FROM knowledge_history ORDER BY changed_at DESC").fetchall()
            return [dict(r) for r in rows]
        finally:
            conn.close()


self_learning_engine = SelfLearningEngine()
