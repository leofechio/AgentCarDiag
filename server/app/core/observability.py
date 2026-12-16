"""
observability.py — Persistent, Correlated Real-Time Observability Tracker
- Persists chronological events to SQLite (`observability_events`) with correlation_id & session_id.
- Differentiates `SIMULATED` vs `PHYSICAL` operations.
- Reports `None` (UNAVAILABLE) when token metrics are not provided rather than fake `0`.
- Never interrupts safe diagnostic operations if logging fails.
"""

from __future__ import annotations

from dataclasses import dataclass, field, asdict
from datetime import datetime, timezone
import json
import logging
import time
import uuid
from typing import Any, Dict, List, Optional

from app.core.knowledge_core import knowledge_core

logger = logging.getLogger("cardiag.core.observability")

OBSERVABILITY_SCHEMA = """
CREATE TABLE IF NOT EXISTS observability_events (
    event_id TEXT PRIMARY KEY,
    session_id TEXT NOT NULL,
    correlation_id TEXT NOT NULL,
    event_type TEXT NOT NULL,
    execution_mode TEXT NOT NULL DEFAULT 'PHYSICAL',  -- PHYSICAL | SIMULATED | LOCAL_DETERMINISTIC
    origin TEXT DEFAULT '',
    payload_json TEXT NOT NULL,
    created_at TEXT NOT NULL
);
CREATE INDEX IF NOT EXISTS idx_obs_sess ON observability_events(session_id, created_at);
"""


WORKSHOP_UI_STATES = {
    "WAITING",
    "INVESTIGATING",
    "QUERYING_KNOWLEDGE",
    "COMMUNICATING_VEHICLE",
    "EXECUTING_TEST",
    "ANALYZING",
    "AWAITING_AUTHORIZATION",
    "COMPLETED",
    "FAILED",
}


@dataclass
class ObservabilitySession:
    session_id: str
    correlation_id: str = field(default_factory=lambda: f"corr-{uuid.uuid4().hex[:10]}")
    started_at_utc: str = field(default_factory=lambda: datetime.now(timezone.utc).isoformat())
    started_mono: float = field(default_factory=time.monotonic)
    ui_state: str = "WAITING"
    current_phase: str = "IDLE"
    current_procedure: str = ""
    knowledge_consulted: List[str] = field(default_factory=list)
    unknowns_identified: List[str] = field(default_factory=list)
    sources_researched: List[Dict[str, Any]] = field(default_factory=list)
    hypotheses_tested: List[Dict[str, Any]] = field(default_factory=list)
    results_found: List[Dict[str, Any]] = field(default_factory=list)
    knowledge_updates: List[Dict[str, Any]] = field(default_factory=list)
    evidences_collected: List[str] = field(default_factory=list)
    prompt_tokens: Optional[int] = None
    output_tokens: Optional[int] = None
    llm_calls: int = 0

    def to_dict(self) -> Dict[str, Any]:
        d = asdict(self)
        d["elapsed_ms"] = round((time.monotonic() - self.started_mono) * 1000.0, 2)
        d["tokens_status"] = "MEASURED" if self.prompt_tokens is not None else "UNAVAILABLE"
        d.pop("started_mono", None)
        return d


class AgentObservabilityTracker:
    """Centralized, SQLite-backed observability state for live workshop & API monitoring."""

    def __init__(self) -> None:
        self._sessions: Dict[str, ObservabilitySession] = {}
        try:
            with knowledge_core._db() as conn:
                conn.executescript(OBSERVABILITY_SCHEMA)
                conn.commit()
        except Exception as exc:
            logger.warning(f"[Observability] Schema init warning: {exc}")

    def _emit_event(
        self,
        session_id: str,
        event_type: str,
        payload: Dict[str, Any],
        execution_mode: str = "LOCAL_DETERMINISTIC",
        origin: str = "",
    ) -> None:
        try:
            s = self.get_or_create(session_id)
            now = datetime.now(timezone.utc).isoformat()
            with knowledge_core._db() as conn:
                conn.execute(
                    "INSERT INTO observability_events VALUES (?,?,?,?,?,?,?,?)",
                    (
                        f"evt-{uuid.uuid4().hex[:12]}",
                        session_id,
                        s.correlation_id,
                        event_type,
                        execution_mode,
                        origin,
                        json.dumps(payload, ensure_ascii=False, default=str),
                        now,
                    ),
                )
                conn.commit()
        except Exception as exc:
            logger.debug(f"[Observability] Non-blocking persist warning: {exc}")

    def get_or_create(self, session_id: str = "default") -> ObservabilitySession:
        if session_id not in self._sessions:
            self._sessions[session_id] = ObservabilitySession(session_id=session_id)
        return self._sessions[session_id]

    def set_ui_state(self, session_id: str, ui_state: str, detail: str = "") -> None:
        state = ui_state.strip().upper()
        if state not in WORKSHOP_UI_STATES:
            raise ValueError(f"Estado UI inválido: {ui_state}")
        s = self.get_or_create(session_id)
        s.ui_state = state
        if detail:
            s.current_procedure = detail
        self._emit_event(session_id, "UI_STATE_CHANGE", {"ui_state": state, "detail": detail})

    def set_phase(self, session_id: str, phase: str, procedure: str = "", execution_mode: str = "LOCAL_DETERMINISTIC") -> None:
        s = self.get_or_create(session_id)
        s.current_phase = phase
        if procedure:
            s.current_procedure = procedure
        phase_to_ui = {
            "IDLE": "WAITING",
            "DISCOVERY": "INVESTIGATING",
            "WEB_RESEARCH": "QUERYING_KNOWLEDGE",
            "FAST_PATH": "ANALYZING",
            "COMMUNICATION": "COMMUNICATING_VEHICLE",
            "EXPERIMENT": "EXECUTING_TEST",
            "AWAITING_AUTH": "AWAITING_AUTHORIZATION",
            "DONE": "COMPLETED",
            "ERROR": "FAILED",
        }
        if phase.upper() in phase_to_ui:
            s.ui_state = phase_to_ui[phase.upper()]
        self._emit_event(session_id, "PHASE_CHANGE", {"phase": phase, "ui_state": s.ui_state, "procedure": procedure}, execution_mode=execution_mode)

    def record_knowledge_query(self, session_id: str, query_desc: str) -> None:
        s = self.get_or_create(session_id)
        s.knowledge_consulted.append(query_desc)
        self._emit_event(session_id, "KNOWLEDGE_QUERY", {"query": query_desc})

    def record_unknown(self, session_id: str, gap: str) -> None:
        s = self.get_or_create(session_id)
        if gap not in s.unknowns_identified:
            s.unknowns_identified.append(gap)
        self._emit_event(session_id, "KNOWLEDGE_GAP", {"gap": gap})

    def record_research_source(self, session_id: str, source: Dict[str, Any]) -> None:
        s = self.get_or_create(session_id)
        s.sources_researched.append(source)
        self._emit_event(session_id, "EXTERNAL_RESEARCH", {"url": source.get("url"), "title": source.get("title")}, origin=str(source.get("origin", "")))

    def record_hypothesis(self, session_id: str, hypothesis: Dict[str, Any]) -> None:
        s = self.get_or_create(session_id)
        s.hypotheses_tested.append(hypothesis)
        self._emit_event(session_id, "HYPOTHESIS", hypothesis)

    def record_result(self, session_id: str, result: Dict[str, Any], execution_mode: str = "LOCAL_DETERMINISTIC") -> None:
        s = self.get_or_create(session_id)
        s.results_found.append(result)
        self._emit_event(session_id, "RESULT", result, execution_mode=execution_mode)

    def record_knowledge_update(self, session_id: str, update: Dict[str, Any]) -> None:
        s = self.get_or_create(session_id)
        s.knowledge_updates.append(update)
        self._emit_event(session_id, "KNOWLEDGE_UPDATE", update)

    def record_evidence(self, session_id: str, artifact_id: str, execution_mode: str = "PHYSICAL") -> None:
        s = self.get_or_create(session_id)
        s.evidences_collected.append(artifact_id)
        self._emit_event(session_id, "EVIDENCE_COLLECTED", {"artifact_id": artifact_id}, execution_mode=execution_mode)

    def record_llm_usage(
        self,
        session_id: str,
        calls: int,
        prompt_tokens: Optional[int],
        output_tokens: Optional[int],
    ) -> None:
        s = self.get_or_create(session_id)
        s.llm_calls += calls
        if prompt_tokens is not None:
            s.prompt_tokens = (s.prompt_tokens or 0) + prompt_tokens
        if output_tokens is not None:
            s.output_tokens = (s.output_tokens or 0) + output_tokens
        self._emit_event(
            session_id,
            "LLM_USAGE",
            {"calls": calls, "prompt_tokens": prompt_tokens, "output_tokens": output_tokens},
            execution_mode="EXTERNAL_LLM",
        )

    def get_timeline(self, session_id: str, limit: int = 100) -> List[Dict[str, Any]]:
        try:
            with knowledge_core._db() as conn:
                rows = conn.execute(
                    "SELECT * FROM observability_events WHERE session_id=? ORDER BY created_at ASC LIMIT ?",
                    (session_id, limit),
                ).fetchall()
                return [dict(r) for r in rows]
        except Exception:
            return []

    def get_snapshot(self, session_id: Optional[str] = None) -> Dict[str, Any]:
        if session_id:
            snap = self.get_or_create(session_id).to_dict()
            snap["timeline"] = self.get_timeline(session_id)
            return snap
        return {
            "active_sessions": len(self._sessions),
            "sessions": {k: v.to_dict() for k, v in self._sessions.items()},
        }


observability = AgentObservabilityTracker()
