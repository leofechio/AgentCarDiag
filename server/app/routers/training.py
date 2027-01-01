"""
training.py — Endpoints do Diagnostic Training Mode v1 (/api/training/*)
"""

from __future__ import annotations

from typing import Any, Dict, List, Optional
from fastapi import APIRouter, HTTPException
from pydantic import BaseModel, Field

from app.simulators.diagnostic_training import training_manager
from app.core.log_replay_analyzer import get_replay_summary

router = APIRouter(prefix="/api/training", tags=["Diagnostic Training Mode"])


class StartSessionRequest(BaseModel):
    case_id: str


class MeasureRequest(BaseModel):
    action: str
    params: Optional[Dict[str, Any]] = None


class SubmitDiagnosisRequest(BaseModel):
    data_interpretation: str = ""
    hypotheses: List[str] = Field(default_factory=list)
    tests_performed: List[str] = Field(default_factory=list)
    root_cause: str = ""
    concludes_normal: bool = False
    confirmation_procedure: List[str] = Field(default_factory=list)
    agent_version: str = "agent_v1"


@router.get("/cases")
def list_training_cases() -> Dict[str, Any]:
    return {"cases": training_manager.list_cases()}


@router.post("/sessions")
def start_training_session(req: StartSessionRequest) -> Dict[str, Any]:
    try:
        return training_manager.start_session(req.case_id)
    except KeyError as exc:
        raise HTTPException(status_code=404, detail=str(exc)) from exc


@router.post("/sessions/{session_id}/measure")
def measure_training_session(session_id: str, req: MeasureRequest) -> Dict[str, Any]:
    try:
        return training_manager.run_measurement(session_id, req.action, req.params)
    except KeyError as exc:
        raise HTTPException(status_code=404, detail=str(exc)) from exc


@router.post("/sessions/{session_id}/submit")
def submit_training_diagnosis(session_id: str, req: SubmitDiagnosisRequest) -> Dict[str, Any]:
    try:
        return training_manager.submit_diagnosis(
            session_id=session_id,
            submission=req.model_dump(exclude={"agent_version"}),
            agent_version=req.agent_version,
        )
    except KeyError as exc:
        raise HTTPException(status_code=404, detail=str(exc)) from exc
    except ValueError as exc:
        raise HTTPException(status_code=409, detail=str(exc)) from exc


@router.get("/dashboard")
def get_training_dashboard() -> Dict[str, Any]:
    return training_manager.get_dashboard()


@router.get("/replay/summary")
def get_real_logs_replay_summary() -> Dict[str, Any]:
    return get_replay_summary()
