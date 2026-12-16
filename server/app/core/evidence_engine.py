"""
evidence_engine.py — Epistemic Forensic Ledger (Observations, Evidences, Hypotheses, Tests, Confirmations, Conclusions)
AgentCarDiag Core Engineering Platform (Etapas 2, 3 & 4)
"""

from __future__ import annotations

from dataclasses import dataclass, field, asdict
from datetime import datetime, timezone
import hashlib
import json
import logging
import uuid
from typing import Any, Dict, List, Optional

import aiosqlite
from app.config import DB_PATH

logger = logging.getLogger("cardiag.core.evidence_engine")

EPISTEMIC_TYPES = {
    "OBSERVATION",
    "EVIDENCE",
    "HYPOTHESIS",
    "DISCRIMINATORY_TEST",
    "CONFIRMATION",
    "CONCLUSION",
}

EPISTEMIC_SCHEMA_SQL = """
CREATE TABLE IF NOT EXISTS epistemic_artifacts (
    artifact_id     TEXT PRIMARY KEY,
    session_id      TEXT NOT NULL,
    artifact_type   TEXT NOT NULL,
    title           TEXT NOT NULL,
    summary         TEXT NOT NULL,
    module_id       TEXT DEFAULT '',
    protocol        TEXT DEFAULT '',
    obd_pin         INTEGER DEFAULT 7,
    command_sent    TEXT DEFAULT '',
    raw_response    TEXT DEFAULT '',
    decoded_value   TEXT DEFAULT '',
    reference_range TEXT DEFAULT '',
    confidence      REAL DEFAULT 1.0,
    status          TEXT DEFAULT 'ACTIVE',
    parent_ids_json TEXT DEFAULT '[]',
    metadata_json   TEXT DEFAULT '{}',
    prev_hash       TEXT DEFAULT 'GENESIS',
    artifact_hash   TEXT NOT NULL,
    created_at      TEXT NOT NULL
);
CREATE INDEX IF NOT EXISTS idx_epistemic_session ON epistemic_artifacts(session_id, artifact_type, created_at);
"""


@dataclass
class EpistemicArtifact:
    session_id: str
    artifact_type: str  # OBSERVATION | EVIDENCE | HYPOTHESIS | DISCRIMINATORY_TEST | CONFIRMATION | CONCLUSION
    title: str
    summary: str
    module_id: str = ""
    protocol: str = ""
    obd_pin: int = 7
    command_sent: str = ""
    raw_response: str = ""
    decoded_value: str = ""
    reference_range: str = ""
    confidence: float = 1.0
    status: str = "ACTIVE"
    parent_ids: List[str] = field(default_factory=list)
    metadata: Dict[str, Any] = field(default_factory=dict)
    artifact_id: str = field(default_factory=lambda: f"ep-{uuid.uuid4().hex[:12]}")
    prev_hash: str = "GENESIS"
    artifact_hash: str = ""
    created_at: str = field(default_factory=lambda: datetime.now(timezone.utc).isoformat())

    def __post_init__(self) -> None:
        self.artifact_type = self.artifact_type.strip().upper()
        if self.artifact_type not in EPISTEMIC_TYPES:
            raise ValueError(f"Invalid epistemic artifact_type: {self.artifact_type}. Must be one of {EPISTEMIC_TYPES}")
        if not self.artifact_hash:
            self.artifact_hash = self.compute_hash()

    def compute_hash(self) -> str:
        payload = json.dumps(
            {
                "artifact_id": self.artifact_id,
                "session_id": self.session_id,
                "artifact_type": self.artifact_type,
                "title": self.title,
                "summary": self.summary,
                "module_id": self.module_id,
                "protocol": self.protocol,
                "command_sent": self.command_sent,
                "raw_response": self.raw_response,
                "decoded_value": self.decoded_value,
                "parent_ids": self.parent_ids,
                "prev_hash": self.prev_hash,
                "created_at": self.created_at,
            },
            sort_keys=True,
            default=str,
        ).encode("utf-8")
        return hashlib.sha256(payload).hexdigest()[:24]

    def to_dict(self) -> Dict[str, Any]:
        return asdict(self)


class EvidenceEngine:
    """
    Manages the cryptographically hash-chained epistemic ledger for diagnostic sessions.
    Ensures every diagnostic conclusion is traceable through:
    Observations -> Evidences -> Hypotheses -> Discriminatory Tests -> Confirmations -> Conclusions.
    """

    def __init__(self) -> None:
        self._memory_chains: Dict[str, List[EpistemicArtifact]] = {}
        self._schema_initialized: bool = False

    async def ensure_schema(self) -> None:
        if self._schema_initialized:
            return
        try:
            async with aiosqlite.connect(DB_PATH) as db:
                await db.executescript(EPISTEMIC_SCHEMA_SQL)
                await db.commit()
            self._schema_initialized = True
        except Exception as exc:
            logger.warning(f"[EvidenceEngine] SQLite schema init warning: {exc}")

    async def record_artifact(
        self,
        session_id: str,
        artifact_type: str,
        title: str,
        summary: str,
        module_id: str = "",
        protocol: str = "",
        obd_pin: int = 7,
        command_sent: str = "",
        raw_response: str = "",
        decoded_value: str = "",
        reference_range: str = "",
        confidence: float = 1.0,
        status: str = "ACTIVE",
        parent_ids: Optional[List[str]] = None,
        metadata: Optional[Dict[str, Any]] = None,
    ) -> EpistemicArtifact:
        await self.ensure_schema()
        chain = self._memory_chains.setdefault(session_id, [])
        prev_hash = chain[-1].artifact_hash if chain else "GENESIS"

        artifact = EpistemicArtifact(
            session_id=session_id,
            artifact_type=artifact_type,
            title=title,
            summary=summary,
            module_id=module_id,
            protocol=protocol,
            obd_pin=obd_pin,
            command_sent=command_sent,
            raw_response=raw_response,
            decoded_value=decoded_value,
            reference_range=reference_range,
            confidence=confidence,
            status=status,
            parent_ids=parent_ids or [],
            metadata=metadata or {},
            prev_hash=prev_hash,
        )
        chain.append(artifact)

        try:
            async with aiosqlite.connect(DB_PATH) as db:
                await db.execute(
                    """
                    INSERT OR REPLACE INTO epistemic_artifacts (
                        artifact_id, session_id, artifact_type, title, summary,
                        module_id, protocol, obd_pin, command_sent, raw_response,
                        decoded_value, reference_range, confidence, status,
                        parent_ids_json, metadata_json, prev_hash, artifact_hash, created_at
                    ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
                    """,
                    (
                        artifact.artifact_id,
                        artifact.session_id,
                        artifact.artifact_type,
                        artifact.title,
                        artifact.summary,
                        artifact.module_id,
                        artifact.protocol,
                        artifact.obd_pin,
                        artifact.command_sent,
                        artifact.raw_response,
                        artifact.decoded_value,
                        artifact.reference_range,
                        artifact.confidence,
                        artifact.status,
                        json.dumps(artifact.parent_ids, ensure_ascii=False),
                        json.dumps(artifact.metadata, ensure_ascii=False, default=str),
                        artifact.prev_hash,
                        artifact.artifact_hash,
                        artifact.created_at,
                    ),
                )
                await db.commit()
        except Exception as exc:
            logger.error(f"[EvidenceEngine] Failed to persist artifact {artifact.artifact_id} to SQLite: {exc}")

        return artifact

    async def record_artifacts_batch(
        self,
        session_id: str,
        items: List[Dict[str, Any]],
    ) -> List[EpistemicArtifact]:
        """Persist multiple epistemic artifacts in a single SQLite transaction (eliminates N+1 connection overhead)."""
        if not items:
            return []
        await self.ensure_schema()
        chain = self._memory_chains.setdefault(session_id, [])
        created: List[EpistemicArtifact] = []
        rows: List[tuple] = []

        for item in items:
            prev_hash = chain[-1].artifact_hash if chain else "GENESIS"
            artifact = EpistemicArtifact(
                session_id=session_id,
                artifact_type=item["artifact_type"],
                title=item["title"],
                summary=item["summary"],
                module_id=item.get("module_id", ""),
                protocol=item.get("protocol", ""),
                obd_pin=item.get("obd_pin", 7),
                command_sent=item.get("command_sent", ""),
                raw_response=item.get("raw_response", ""),
                decoded_value=item.get("decoded_value", ""),
                reference_range=item.get("reference_range", ""),
                confidence=float(item.get("confidence", 1.0)),
                status=item.get("status", "ACTIVE"),
                parent_ids=item.get("parent_ids") or [],
                metadata=item.get("metadata") or {},
                prev_hash=prev_hash,
            )
            chain.append(artifact)
            created.append(artifact)
            rows.append(
                (
                    artifact.artifact_id,
                    artifact.session_id,
                    artifact.artifact_type,
                    artifact.title,
                    artifact.summary,
                    artifact.module_id,
                    artifact.protocol,
                    artifact.obd_pin,
                    artifact.command_sent,
                    artifact.raw_response,
                    artifact.decoded_value,
                    artifact.reference_range,
                    artifact.confidence,
                    artifact.status,
                    json.dumps(artifact.parent_ids, ensure_ascii=False),
                    json.dumps(artifact.metadata, ensure_ascii=False, default=str),
                    artifact.prev_hash,
                    artifact.artifact_hash,
                    artifact.created_at,
                )
            )

        try:
            async with aiosqlite.connect(DB_PATH) as db:
                await db.executemany(
                    """
                    INSERT OR REPLACE INTO epistemic_artifacts (
                        artifact_id, session_id, artifact_type, title, summary,
                        module_id, protocol, obd_pin, command_sent, raw_response,
                        decoded_value, reference_range, confidence, status,
                        parent_ids_json, metadata_json, prev_hash, artifact_hash, created_at
                    ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
                    """,
                    rows,
                )
                await db.commit()
        except Exception as exc:
            logger.error(f"[EvidenceEngine] Failed batch persist ({len(rows)} artifacts): {exc}")

        try:
            from app.core.observability import observability
            for art in created:
                observability.record_evidence(session_id, art.artifact_id)
        except Exception:
            pass

        return created

    async def get_session_epistemic_state(self, session_id: str) -> Dict[str, Any]:
        await self.ensure_schema()
        artifacts = list(self._memory_chains.get(session_id, []))
        if not artifacts:
            try:
                async with aiosqlite.connect(DB_PATH) as db:
                    db.row_factory = aiosqlite.Row
                    async with db.execute(
                        "SELECT * FROM epistemic_artifacts WHERE session_id = ? ORDER BY created_at ASC",
                        (session_id,),
                    ) as cur:
                        rows = await cur.fetchall()
                        for r in rows:
                            artifacts.append(
                                EpistemicArtifact(
                                    artifact_id=r["artifact_id"],
                                    session_id=r["session_id"],
                                    artifact_type=r["artifact_type"],
                                    title=r["title"],
                                    summary=r["summary"],
                                    module_id=r["module_id"],
                                    protocol=r["protocol"],
                                    obd_pin=r["obd_pin"],
                                    command_sent=r["command_sent"],
                                    raw_response=r["raw_response"],
                                    decoded_value=r["decoded_value"],
                                    reference_range=r["reference_range"],
                                    confidence=r["confidence"],
                                    status=r["status"],
                                    parent_ids=json.loads(r["parent_ids_json"] or "[]"),
                                    metadata=json.loads(r["metadata_json"] or "{}"),
                                    prev_hash=r["prev_hash"],
                                    artifact_hash=r["artifact_hash"],
                                    created_at=r["created_at"],
                                )
                            )
                        if artifacts:
                            self._memory_chains[session_id] = artifacts
            except Exception as exc:
                logger.warning(f"[EvidenceEngine] Error loading artifacts for session {session_id}: {exc}")

        grouped: Dict[str, List[Dict[str, Any]]] = {
            "observations": [],
            "evidences": [],
            "hypotheses": [],
            "discriminatory_tests": [],
            "confirmations": [],
            "conclusions": [],
        }
        key_map = {
            "OBSERVATION": "observations",
            "EVIDENCE": "evidences",
            "HYPOTHESIS": "hypotheses",
            "DISCRIMINATORY_TEST": "discriminatory_tests",
            "CONFIRMATION": "confirmations",
            "CONCLUSION": "conclusions",
        }
        chain_valid = True
        expected_prev = "GENESIS"
        for art in artifacts:
            if art.prev_hash != expected_prev:
                chain_valid = False
            expected_prev = art.artifact_hash
            grouped[key_map[art.artifact_type]].append(art.to_dict())

        return {
            "session_id": session_id,
            "total_artifacts": len(artifacts),
            "chain_integrity_verified": chain_valid,
            **grouped,
        }


evidence_engine = EvidenceEngine()
