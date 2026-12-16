"""
observability.py — Real-Time Agent & Diagnostic Observability Tracker
Tracks active phase, executing procedure, knowledge queries, unknowns/gaps,
researched sources, hypotheses, results, updated knowledge, elapsed time,
tokens consumed, and collected evidences.
"""

from __future__ import annotations

from dataclasses import dataclass, field, asdict
from datetime import datetime, timezone
import time
from typing import Any, Dict, List, Optional


@dataclass
class ObservabilitySession:
    session_id: str
    started_at_utc: str = field(default_factory=lambda: datetime.now(timezone.utc).isoformat())
    started_mono: float = field(default_factory=time.monotonic)
    current_phase: str = "IDLE"
    current_procedure: str = ""
    knowledge_consulted: List[str] = field(default_factory=list)
    unknowns_identified: List[str] = field(default_factory=list)
    sources_researched: List[Dict[str, Any]] = field(default_factory=list)
    hypotheses_tested: List[Dict[str, Any]] = field(default_factory=list)
    results_found: List[Dict[str, Any]] = field(default_factory=list)
    knowledge_updates: List[Dict[str, Any]] = field(default_factory=list)
    evidences_collected: List[str] = field(default_factory=list)
    prompt_tokens: int = 0
    output_tokens: int = 0
    llm_calls: int = 0

    def to_dict(self) -> Dict[str, Any]:
        d = asdict(self)
        d["elapsed_ms"] = round((time.monotonic() - self.started_mono) * 1000.0, 2)
        d.pop("started_mono", None)
        return d


class AgentObservabilityTracker:
    """Centralized observability state for live workshop & API monitoring."""

    def __init__(self) -> None:
        self._sessions: Dict[str, ObservabilitySession] = {}

    def get_or_create(self, session_id: str = "default") -> ObservabilitySession:
        if session_id not in self._sessions:
            self._sessions[session_id] = ObservabilitySession(session_id=session_id)
        return self._sessions[session_id]

    def set_phase(self, session_id: str, phase: str, procedure: str = "") -> None:
        s = self.get_or_create(session_id)
        s.current_phase = phase
        if procedure:
            s.current_procedure = procedure

    def record_knowledge_query(self, session_id: str, query_desc: str) -> None:
        s = self.get_or_create(session_id)
        s.knowledge_consulted.append(query_desc)

    def record_unknown(self, session_id: str, gap: str) -> None:
        s = self.get_or_create(session_id)
        if gap not in s.unknowns_identified:
            s.unknowns_identified.append(gap)

    def record_research_source(self, session_id: str, source: Dict[str, Any]) -> None:
        s = self.get_or_create(session_id)
        s.sources_researched.append(source)

    def record_hypothesis(self, session_id: str, hypothesis: Dict[str, Any]) -> None:
        s = self.get_or_create(session_id)
        s.hypotheses_tested.append(hypothesis)

    def record_result(self, session_id: str, result: Dict[str, Any]) -> None:
        s = self.get_or_create(session_id)
        s.results_found.append(result)

    def record_knowledge_update(self, session_id: str, update: Dict[str, Any]) -> None:
        s = self.get_or_create(session_id)
        s.knowledge_updates.append(update)

    def record_evidence(self, session_id: str, artifact_id: str) -> None:
        s = self.get_or_create(session_id)
        s.evidences_collected.append(artifact_id)

    def record_llm_usage(self, session_id: str, calls: int, prompt_tokens: int, output_tokens: int) -> None:
        s = self.get_or_create(session_id)
        s.llm_calls += calls
        s.prompt_tokens += prompt_tokens
        s.output_tokens += output_tokens

    def get_snapshot(self, session_id: Optional[str] = None) -> Dict[str, Any]:
        if session_id:
            return self.get_or_create(session_id).to_dict()
        return {
            "active_sessions": len(self._sessions),
            "sessions": {k: v.to_dict() for k, v in self._sessions.items()},
        }


observability = AgentObservabilityTracker()
