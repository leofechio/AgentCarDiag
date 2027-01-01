"""
teltonika.py — Endpoints do Módulo Teltonika FMC650 (Caminhões Europeus / Logística)
"""

from __future__ import annotations

from typing import Any, Dict, Optional
from fastapi import APIRouter, HTTPException
from pydantic import BaseModel, Field

from app.core.fleet_degradation_engine import fleet_degradation_engine
from app.core.teltonika_fmc650 import (
    evaluate_truck_telemetry,
    get_fmc650_reference,
    parse_codec8e_packet,
)
from app.core.teltonika_tcp_server import (
    format_instant_alert,
    generate_pre_workshop_report,
    teltonika_tcp_server,
)

router = APIRouter(prefix="/api/fleet/teltonika/fmc650", tags=["Teltonika FMC650 Heavy-Duty Fleet"])


class FMC650IngestIORequest(BaseModel):
    io_elements: Dict[str, Any] = Field(..., description="Mapa de AVL IDs (ex.: '10494', '10428', '10349', '10455')")
    truck_info: Optional[Dict[str, Any]] = None


class FMC650Codec8ERequest(BaseModel):
    raw_hex: str = Field(..., description="Pacote binário Teltonika Codec 8 Extended (0x8E) em hexadecimal")
    truck_info: Optional[Dict[str, Any]] = None


class FMC650PreWorkshopRequest(BaseModel):
    imei: str = Field(default="352093081234567", min_length=10, max_length=20)
    io_elements: Optional[Dict[str, Any]] = None
    raw_hex: Optional[str] = None
    truck_info: Optional[Dict[str, Any]] = None


class FMC650TrendSampleRequest(BaseModel):
    truck_id: str = Field(..., min_length=3, max_length=64)
    coolant_temp_c: Optional[float] = None
    dpf_soot_pct: Optional[float] = None
    dpf_diff_pressure_kpa: Optional[float] = None
    battery_voltage_v: Optional[float] = None
    injector_max_corr_mg: Optional[float] = None
    truck_info: Optional[Dict[str, Any]] = None


@router.get("/savings-dashboard")
def fmc650_savings_dashboard() -> Dict[str, Any]:
    """Painel Sprint 2: Degradação Silenciosa & Dinheiro Salvo em Quebras Evitadas (€)."""
    return fleet_degradation_engine.get_savings_dashboard()


@router.post("/trend-sample")
def fmc650_trend_sample(req: FMC650TrendSampleRequest) -> Dict[str, Any]:
    """Registra amostra de tendência de um caminhão e detecta degradação silenciosa."""
    sample = req.model_dump(exclude={"truck_id", "truck_info"}, exclude_none=True)
    if not sample:
        raise HTTPException(status_code=400, detail="Informe ao menos uma métrica de telemetria.")
    return fleet_degradation_engine.record_sample(req.truck_id, sample, truck_info=req.truck_info)


@router.get("/reference")
def fmc650_reference() -> Dict[str, Any]:
    return get_fmc650_reference()


@router.get("/status")
def fmc650_tcp_status() -> Dict[str, Any]:
    return teltonika_tcp_server.get_status()


@router.post("/ingest-io")
def fmc650_ingest_io(req: FMC650IngestIORequest) -> Dict[str, Any]:
    try:
        return evaluate_truck_telemetry(req.io_elements, truck_info=req.truck_info)
    except (ValueError, TypeError) as exc:
        raise HTTPException(status_code=400, detail=f"Valor AVL IO inválido: {exc}") from exc


@router.post("/parse-codec8e")
def fmc650_parse_codec8e(req: FMC650Codec8ERequest) -> Dict[str, Any]:
    try:
        parsed = parse_codec8e_packet(req.raw_hex)
        first_io = parsed["records"][0]["io"] if parsed["records"] else {}
        diagnosis = evaluate_truck_telemetry(first_io, truck_info=req.truck_info)
    except (ValueError, TypeError) as exc:
        raise HTTPException(status_code=400, detail=str(exc)) from exc
    return {"packet": parsed, "diagnosis": diagnosis}


@router.post("/pre-workshop-report")
async def fmc650_pre_workshop_report(req: FMC650PreWorkshopRequest) -> Dict[str, Any]:
    """Gera Laudo Pré-Oficina (HTML/QR) + alerta instantâneo pronto para Telegram/WhatsApp."""
    if not req.io_elements and not req.raw_hex:
        raise HTTPException(status_code=400, detail="Informe 'io_elements' ou 'raw_hex'.")
    try:
        if req.raw_hex:
            parsed = parse_codec8e_packet(req.raw_hex)
            io_map = parsed["records"][0]["io"] if parsed["records"] else {}
        else:
            io_map = req.io_elements or {}
        diagnosis = evaluate_truck_telemetry(io_map, truck_info=req.truck_info)
    except (ValueError, TypeError) as exc:
        raise HTTPException(status_code=400, detail=str(exc)) from exc

    report_meta = await generate_pre_workshop_report(diagnosis, imei=req.imei)
    alert_message = format_instant_alert(diagnosis, imei=req.imei, report_url=report_meta["view_url"])
    return {
        "diagnosis": diagnosis,
        "pre_workshop_report": report_meta,
        "alert_message": alert_message,
    }
