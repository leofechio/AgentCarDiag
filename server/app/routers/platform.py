"""
platform.py — Unified Engineering Platform Router (Etapas 2 a 9)
Exposes:
- /api/platform/health          (Health Monitor, Spool Integrity, Event Bus, Connections)
- /api/platform/devices         (Device Manager, Capability Verification, Safety Policy Guard)
- /api/platform/protocols/plan  (Protocol Engine Init Plan & Command Validation)
- /api/platform/protocols/decode-pid (PID Decoding with 8-bit 255 kPa Saturation Trap Detection)
- /api/platform/knowledge/cases (10 Anonymized Real Field Cases Search & Graph)
- /api/platform/epistemic/analyze (Epistemic Engine + Hybrid AI Orchestrator with HallucinationGuard)
- /api/platform/epistemic/ledger/{session_id} (Hash-Chained Epistemic Ledger)
- /api/platform/flight/ingest   (Adaptive Flight Recorder Sample Ingestion)
- /api/platform/flight/marker   (Manual & Auto Event Markers)
- /api/platform/flight/replay/{session_id} (Crash Recovery & Deterministic Replay)
- /api/platform/flight/sync     (Multi-Device Temporal Synchronization)
"""

from __future__ import annotations

from typing import Any, Dict, List, Optional
from fastapi import APIRouter, Depends, HTTPException, Query
from pydantic import BaseModel, Field

from app.dependencies import verify_credentials

from app.core import (
    event_bus,
    device_manager,
    safety_guard,
    protocol_engine,
    evidence_engine,
    knowledge_engine,
    epistemic_diagnostic_engine,
    flight_recorder,
    ai_orchestrator,
    health_monitor,
)
from app.core.vci_manager import vci_manager

router = APIRouter(prefix="/api/platform", tags=["Engineering Platform v2"])


# ─── Request Schemas ──────────────────────────────────────────────────────────

class CapabilityCheckRequest(BaseModel):
    device_family: str = Field(..., description="vlinker_mc_plus | launch_dbscar_vii | hantek_1008c | esp32s3_scanner")
    protocol: str = Field(..., description="Protocol identifier (e.g., ISO_14230_4_KWP_FAST, ISO_9141_2_5BAUD)")
    obd_pin: int = Field(default=7, ge=1, le=16)


class CommandSafetyCheckRequest(BaseModel):
    command: str
    authorization_token: Optional[str] = None
    authorized_scope: Optional[List[str]] = None


class ProtocolPlanRequest(BaseModel):
    mode: str = Field(default="CAN_11B", description="CAN_11B | ISO9141 | KWP_5BAUD | KWP_FAST | VAG_KWP_NATIVE | RENAULT_KWP_ON_CAN")
    tx_id: str = Field(default="7E0")
    rx_id: str = Field(default="7E8")
    kline_target_addr: str = Field(default="10")


class PidDecodeRequest(BaseModel):
    pid: str
    data_bytes: List[int]


class EpistemicAnalyzeRequest(BaseModel):
    session_id: str = Field(default="default_session")
    vehicle_profile: str = Field(default="vw_group")
    symptoms: List[str] = Field(default_factory=list)
    dtcs: List[str] = Field(default_factory=list)
    can_telemetry: Dict[str, Any] = Field(default_factory=dict)
    scope_telemetry: Dict[str, Any] = Field(default_factory=dict)
    uds_dids: Dict[str, Any] = Field(default_factory=dict)
    device_family: str = Field(default="vlinker_mc_plus")
    allow_external_llm: bool = Field(default=False)


class EpistemicArtifactCreateRequest(BaseModel):
    session_id: str
    artifact_type: str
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


class FlightSampleIngestRequest(BaseModel):
    session_id: str
    values: Dict[str, Any]
    raw_hex_map: Dict[str, str] = Field(default_factory=dict)
    device_id: str = "vlinker_mc_plus_ble"
    protocol: str = "ISO_15765_4_CAN_11B_500K"
    profile: str = "turbo_diesel"


class FlightMarkerCreateRequest(BaseModel):
    session_id: str
    code: str
    description: str
    snapshot: Dict[str, Any] = Field(default_factory=dict)


class TemporalSyncRequest(BaseModel):
    obd_samples: List[Dict[str, Any]]
    scope_captures: List[Dict[str, Any]]
    max_window_ms: float = 1500.0


# ─── 1. Health Monitor & Event Bus ────────────────────────────────────────────

@router.get("/health")
async def get_platform_health():
    """Returns comprehensive health metrics for storage, CAN/event spool, connections, and devices."""
    return await health_monitor.get_comprehensive_health()


@router.get("/readiness")
async def get_workshop_readiness():
    """10-Point Workshop Pre-Operation Readiness Check (READY / READY_WITH_LIMITATIONS / NOT_READY)."""
    return await health_monitor.get_workshop_readiness()


@router.get("/events")
async def list_recent_events(
    topic_prefix: Optional[str] = Query(None),
    session_id: Optional[str] = Query(None),
    limit: int = Query(100, ge=1, le=500),
):
    return {
        "metrics": event_bus.get_metrics(),
        "events": event_bus.get_recent_events(topic_prefix=topic_prefix, session_id=session_id, limit=limit),
    }


# ─── 2. Device Manager & Safety Policy Guard ──────────────────────────────────

@router.get("/devices")
async def list_platform_devices():
    return {"devices": device_manager.list_devices()}


@router.post("/devices/verify-capability")
async def verify_device_capability(req: CapabilityCheckRequest):
    return device_manager.verify_pin_and_protocol_capability(
        device_family=req.device_family,
        protocol=req.protocol,
        obd_pin=req.obd_pin,
    )


@router.post("/safety/validate-command")
async def validate_command_safety_endpoint(req: CommandSafetyCheckRequest):
    scope_set = set(req.authorized_scope) if req.authorized_scope else None
    allowed, reason = safety_guard.validate_command_safety(
        raw_command=req.command,
        explicit_authorization_token=req.authorization_token,
        authorized_scope=scope_set,
    )
    return {"command": req.command, "allowed": allowed, "reason": reason}


# ─── 3. Protocol Engine ───────────────────────────────────────────────────────

@router.post("/protocols/plan")
async def build_protocol_init_plan(req: ProtocolPlanRequest):
    plan = protocol_engine.build_vlinker_init_plan(
        mode=req.mode,
        tx_id=req.tx_id,
        rx_id=req.rx_id,
        kline_target_addr=req.kline_target_addr,
    )
    return plan.to_dict()


@router.post("/protocols/decode-pid")
async def decode_pid_endpoint(req: PidDecodeRequest):
    return protocol_engine.decode_obd_pid(req.pid, req.data_bytes)


# ─── 4. Knowledge Engine (10 Real Field Cases) ────────────────────────────────

@router.get("/knowledge/cases")
async def search_field_cases(
    vehicle: Optional[str] = Query(None, description="Filter by brand, model, engine, or VIN prefix"),
    module: Optional[str] = Query(None, description="Filter by ECU module name, role, part number, or CAN ID"),
    dtc: Optional[str] = Query(None, description="Filter by DTC code (e.g. P0016, B1C1E-13, P0171, P0251-13, P00AF)"),
    protocol: Optional[str] = Query(None, description="Filter by protocol (e.g. KWP, UDS, ISO_9141, DBSCAR)"),
    symptom: Optional[str] = Query(None, description="Filter by symptom keyword"),
    procedure: Optional[str] = Query(None, description="Filter by discriminatory test or repair procedure"),
    pid_did: Optional[str] = Query(None, description="Filter by PID or UDS DID (e.g. 220407, 2220BD, 010B)"),
    query: Optional[str] = Query(None, description="Free-text search across all fields"),
):
    matches = knowledge_engine.search_cases(
        vehicle=vehicle,
        module=module,
        dtc=dtc,
        protocol=protocol,
        symptom=symptom,
        procedure=procedure,
        pid_did=pid_did,
        query=query,
    )
    return {
        "total_matched": len(matches),
        "cases": matches,
    }


@router.get("/knowledge/cases/{case_id}")
async def get_single_field_case(case_id: str):
    c = knowledge_engine.get_case(case_id)
    if not c:
        raise HTTPException(status_code=404, detail=f"Case '{case_id}' not found.")
    return c


@router.get("/knowledge/graph")
async def get_knowledge_relational_graph():
    return knowledge_engine.build_relational_graph()


# ─── 5. Epistemic Diagnostic Engine, Evidence Ledger & Hybrid AI Orchestrator ─

@router.post("/epistemic/analyze")
async def run_epistemic_diagnosis(req: EpistemicAnalyzeRequest):
    result = await ai_orchestrator.orchestrate_diagnosis(
        session_id=req.session_id,
        vehicle_profile=req.vehicle_profile,
        symptoms=req.symptoms,
        dtcs=req.dtcs,
        can_telemetry=req.can_telemetry,
        scope_telemetry=req.scope_telemetry,
        uds_dids=req.uds_dids,
        device_family=req.device_family,
        allow_external_llm=req.allow_external_llm,
    )
    await event_bus.publish(
        topic="diagnostic.completed",
        payload={
            "session_id": req.session_id,
            "verdict": result["recommendation"].get("veredicto_principal"),
            "confidence": result["recommendation"].get("certeza_pct"),
        },
        source="ai_orchestrator",
        session_id=req.session_id,
        persist_critical=True,
    )
    return result


@router.post("/epistemic/artifact")
async def create_epistemic_artifact(req: EpistemicArtifactCreateRequest):
    try:
        art = await evidence_engine.record_artifact(
            session_id=req.session_id,
            artifact_type=req.artifact_type,
            title=req.title,
            summary=req.summary,
            module_id=req.module_id,
            protocol=req.protocol,
            obd_pin=req.obd_pin,
            command_sent=req.command_sent,
            raw_response=req.raw_response,
            decoded_value=req.decoded_value,
            reference_range=req.reference_range,
            confidence=req.confidence,
            status=req.status,
        )
        return art.to_dict()
    except ValueError as exc:
        raise HTTPException(status_code=400, detail=str(exc))


@router.get("/epistemic/ledger/{session_id}")
async def get_session_epistemic_ledger(session_id: str):
    return await evidence_engine.get_session_epistemic_state(session_id)


# ─── 6. Adaptive Flight Recorder & Multi-Device Sync ──────────────────────────

@router.post("/flight/ingest")
async def ingest_flight_sample(req: FlightSampleIngestRequest):
    res = await flight_recorder.ingest_sample(
        session_id=req.session_id,
        values=req.values,
        raw_hex_map=req.raw_hex_map,
        device_id=req.device_id,
        protocol=req.protocol,
        profile=req.profile,
    )
    if res["sample"]["active_markers"]:
        await event_bus.publish(
            topic="flight.marker",
            payload={
                "session_id": req.session_id,
                "sample_no": res["sample"]["sample_no"],
                "markers": res["sample"]["active_markers"],
            },
            source="flight_recorder",
            session_id=req.session_id,
            persist_critical=True,
        )
    return res


@router.post("/flight/marker")
async def create_flight_marker(req: FlightMarkerCreateRequest):
    marker = await flight_recorder.add_manual_marker(
        session_id=req.session_id,
        code=req.code,
        description=req.description,
        snapshot=req.snapshot,
    )
    return marker


@router.get("/flight/replay/{session_id}")
async def get_flight_replay(
    session_id: str,
    start_sample: int = Query(1, ge=1),
    end_sample: Optional[int] = Query(None),
):
    return await flight_recorder.get_replay_stream(
        session_id=session_id,
        start_sample=start_sample,
        end_sample=end_sample,
    )


@router.post("/flight/recover/{session_id}")
async def recover_flight_session(session_id: str):
    return await flight_recorder.recover_session(session_id)


@router.post("/flight/sync")
async def correlate_obd_and_scope_sync(req: TemporalSyncRequest):
    correlations = flight_recorder.sync_engine.correlate_obd_and_scope_events(
        obd_samples=req.obd_samples,
        scope_captures=req.scope_captures,
        max_window_ms=req.max_window_ms,
    )
    return {
        "correlations_count": len(correlations),
        "correlations": correlations,
    }


# ─── 7. Unified VCI Hardware Abstraction (DBScar VII / vLinker / ESP32-S3) ────

class VCISelectRequest(BaseModel):
    adapter_id: str = Field(
        default="auto",
        description="auto | dbscar7_usb | dbscar7_ble | vlinker_ble | esp32_scanner",
    )


class VCIProtocolSelectRequest(BaseModel):
    protocol: str = Field(default="ISO_15765_4_CAN_11B_500K")
    obd_pin: int = Field(default=7, ge=1, le=16)
    baudrate: Optional[int] = None


class VCIObdReadRequest(BaseModel):
    operation: str = Field(default="pid", description="pid | vin | dtcs | raw")
    payload_hex: str = Field(default="010C", description="OBD/UDS hex payload (read-only)")
    tx_id: str = Field(default="7E0")
    rx_id: str = Field(default="7E8")


@router.get("/vci/discover")
async def discover_vci_hardware():
    """Discover physically connected VCI interfaces (DBScar VII USB/BLE, vLinker BLE, ESP32-S3)."""
    return vci_manager.discover_hardware()


@router.get("/vci/status")
async def get_vci_status():
    """Return active VCI selection mode, adapter state, and available interfaces."""
    return vci_manager.get_status()


@router.post("/vci/select")
async def select_vci_interface(req: VCISelectRequest):
    """Select active VCI interface automatically ('auto') or manually by adapter_id."""
    res = vci_manager.select_vci(req.adapter_id)
    if not res.get("ok"):
        raise HTTPException(status_code=400, detail=res.get("error", "Falha ao selecionar interface VCI."))
    return res


@router.post("/vci/connect")
async def connect_and_init_vci():
    """Connect and initialize the selected VCI hardware (runs non-destructive handshake)."""
    try:
        adapter = vci_manager.get_active_adapter()
    except Exception as exc:
        raise HTTPException(status_code=404, detail=str(exc))
    res = adapter.initialize()
    if not res.get("ok"):
        raise HTTPException(status_code=503, detail=res.get("error", "Falha ao inicializar VCI."))
    return res


@router.post("/vci/disconnect")
async def disconnect_active_vci():
    """Cleanly disconnect the active VCI interface."""
    try:
        adapter = vci_manager.get_active_adapter()
    except Exception as exc:
        raise HTTPException(status_code=404, detail=str(exc))
    return adapter.disconnect()


@router.post("/vci/protocol")
async def configure_vci_protocol(req: VCIProtocolSelectRequest):
    """Select automotive protocol, OBD-II pin, and baudrate on the active VCI."""
    try:
        adapter = vci_manager.get_active_adapter()
    except Exception as exc:
        raise HTTPException(status_code=404, detail=str(exc))
    return adapter.select_protocol(protocol=req.protocol, obd_pin=req.obd_pin, baudrate=req.baudrate)


@router.post("/vci/obd/read")
async def execute_readonly_vci_query(req: VCIObdReadRequest):
    """Execute a strictly read-only OBD-II / UDS query through the active VCI adapter."""
    try:
        adapter = vci_manager.get_active_adapter()
    except Exception as exc:
        raise HTTPException(status_code=404, detail=str(exc))

    op = req.operation.strip().lower()
    try:
        if op == "vin":
            return adapter.read_vin(tx_id=req.tx_id, rx_id=req.rx_id)
        if op == "dtcs":
            return adapter.read_dtcs(tx_id=req.tx_id, rx_id=req.rx_id)
        if op == "pid":
            return adapter.read_pid(req.payload_hex, tx_id=req.tx_id, rx_id=req.rx_id)
        if op == "raw":
            return adapter.transact_readonly(req.payload_hex, tx_id=req.tx_id, rx_id=req.rx_id)
        raise HTTPException(status_code=400, detail=f"Operação '{req.operation}' não suportada. Use: pid, vin, dtcs, raw.")
    except Exception as exc:
        if "BLOCKED" in str(exc).upper() or "SAFETY" in str(exc).upper():
            raise HTTPException(status_code=403, detail=str(exc))
        raise HTTPException(status_code=500, detail=str(exc))


# ─── 8. Unified Tools, Capability Registry, Session Manager & Fast Path ───────

@router.get("/tools")
async def list_unified_agent_tools(category: Optional[str] = Query(None)):
    """Discover all standardized tools available to the AI agent and orchestrator."""
    from app.core.unified_tools import tool_registry
    tools = tool_registry.list_tools(category=category)
    return {"total": len(tools), "tools": tools}


@router.get("/capabilities")
async def list_hardware_capabilities():
    """Return verified vs theoretical hardware capability profiles for all workshop devices."""
    from app.core.device_manager import capability_registry
    return {"profiles": capability_registry.list_profiles()}


@router.get("/session/state")
async def get_communication_session_state():
    """Return persistent operational communication state (VCI, protocol, pin, latency, reuse)."""
    from app.core.session_manager import comm_session_manager
    return comm_session_manager.get_state().to_dict()


@router.get("/fast/vehicle")
async def fast_resolve_vehicle(
    vehicle: str = Query(""),
    brand: str = Query(""),
    year: Optional[int] = Query(None),
    vin: str = Query(""),
):
    """Zero-LLM deterministic vehicle, bus, pin, and adapter resolution."""
    from app.core.fast_execution import fast_engine
    return fast_engine.identify_vehicle(vehicle_text=vehicle, brand=brand, year=year, vin=vin)


@router.get("/knowledge/core/stats")
async def get_knowledge_core_stats():
    """Return SQLite + FTS5 Automotive Knowledge Core statistics and average query latency."""
    from app.core.knowledge_core import knowledge_core
    return knowledge_core.get_stats()


@router.get("/knowledge/core/search")
async def search_knowledge_core_fts(q: str = Query(...), limit: int = Query(25, ge=1, le=100)):
    """Sub-millisecond SQLite FTS5 full-text search across vehicles, ECUs, protocols, parameters, DTCs, and playbooks."""
    from app.core.knowledge_core import knowledge_core
    return knowledge_core.search_fts(q, limit=limit)


@router.get("/knowledge/core/playbooks")
async def list_knowledge_core_playbooks(dtc: Optional[str] = Query(None)):
    """List reusable diagnostic playbooks optionally filtered by DTC."""
    from app.core.knowledge_core import knowledge_core
    return knowledge_core.query_playbooks(dtc=dtc)


@router.get("/observability")
async def get_agent_observability(
    session_id: Optional[str] = Query(None),
    _: dict = Depends(verify_credentials),
):
    """Real-time observability of agent phase, queries, gaps, research, hypotheses, tokens, and evidences."""
    from app.core.observability import observability
    return observability.get_snapshot(session_id=session_id)


@router.get("/discovery/gaps")
async def identify_discovery_gaps(
    vehicle: str = Query(""),
    brand: str = Query(""),
    year: Optional[int] = Query(None),
    dtc: Optional[str] = Query(None),
    ecu: Optional[str] = Query(None),
):
    from app.core.discovery_engine import discovery_engine
    return discovery_engine.identify_knowledge_gap(
        vehicle_text=vehicle, brand=brand, year=year, dtc=dtc, ecu_name=ecu
    )


@router.get("/learning/candidates")
async def list_learning_candidates(status: Optional[str] = Query(None)):
    from app.core.self_learning import self_learning_engine
    return {"candidates": self_learning_engine.list_candidates(status=status)}


@router.post("/learning/promote/{candidate_id}")
async def promote_learning_candidate(
    candidate_id: str,
    correction_reason: str = Query(""),
    auth_data: dict = Depends(verify_credentials),
):
    """
    Promotes a candidate ONLY after executing internal regression checks and verifying
    authenticated identity. Never trusts client-supplied `regression_passed=True`.
    """
    from app.core.self_learning import self_learning_engine
    res = self_learning_engine.validate_and_promote(
        candidate_id=candidate_id,
        authenticated_user=str(auth_data.get("username") or "authenticated_admin"),
        correction_reason=correction_reason,
    )
    if not res.get("ok"):
        raise HTTPException(status_code=400, detail=res.get("error", "Falha na promoção."))
    return res


@router.post("/learning/reject/{candidate_id}")
async def reject_learning_candidate(
    candidate_id: str,
    reason: str = Query("Rejeitado na revisão"),
    auth_data: dict = Depends(verify_credentials),
):
    from app.core.self_learning import self_learning_engine
    res = self_learning_engine.reject_candidate(
        candidate_id=candidate_id,
        reason=reason,
        authenticated_user=str(auth_data.get("username") or "authenticated_admin"),
    )
    if not res.get("ok"):
        raise HTTPException(status_code=400, detail=res.get("error", "Falha ao rejeitar."))
    return res

