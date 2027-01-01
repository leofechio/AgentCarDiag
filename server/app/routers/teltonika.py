"""
teltonika.py — Endpoints do Módulo Teltonika FMC650 (Caminhões Europeus / Logística)
"""

from __future__ import annotations

from typing import Any, Dict, Optional
from fastapi import APIRouter, HTTPException
from pydantic import BaseModel, Field

from app.core.teltonika_fmc650 import (
    evaluate_truck_telemetry,
    get_fmc650_reference,
    parse_codec8e_packet,
)

router = APIRouter(prefix="/api/fleet/teltonika/fmc650", tags=["Teltonika FMC650 Heavy-Duty Fleet"])


class FMC650IngestIORequest(BaseModel):
    io_elements: Dict[str, Any] = Field(..., description="Mapa de AVL IDs (ex.: '10494', '10428', '10349', '10455')")
    truck_info: Optional[Dict[str, Any]] = None


class FMC650Codec8ERequest(BaseModel):
    raw_hex: str = Field(..., description="Pacote binário Teltonika Codec 8 Extended (0x8E) em hexadecimal")
    truck_info: Optional[Dict[str, Any]] = None


@router.get("/reference")
def fmc650_reference() -> Dict[str, Any]:
    return get_fmc650_reference()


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
