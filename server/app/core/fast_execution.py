"""
fast_execution.py — Deterministic Zero-LLM Fast Execution Engine
Executes known diagnostic, protocol, VCI, decoding, and knowledge operations
directly without spending LLM tokens or reasoning turns.
"""

from __future__ import annotations

import logging
import time
from typing import Any, Dict, List, Optional

from app.core.device_manager import device_manager, safety_guard, capability_registry
from app.core.knowledge_engine import knowledge_engine
from app.core.protocol_engine import protocol_engine
from app.core.session_manager import comm_session_manager
from app.core.vci_manager import vci_manager
from app.vin_decoder import vin_service
from dbscar7.dbscar7 import decode_obd2_dtcs, decode_vin_bytes

logger = logging.getLogger("cardiag.core.fast_execution")


class FastExecutionEngine:
    """
    Deterministic Fast Path (0 LLM calls, 0 tokens):
    - VCI identification & selection
    - Vehicle & ECU resolution (VIN / WMI / brand / year)
    - Protocol & OBD pin selection
    - Communication initialization (with SessionManager reuse)
    - VIN, DTC, PID, DID reading & decoding
    - Cached knowledge lookup & deterministic procedure selection
    """

    def identify_vci(self, preferred_adapter: str = "auto") -> Dict[str, Any]:
        t0 = time.perf_counter()
        disc = vci_manager.discover_hardware()
        sel = vci_manager.select_vci(preferred_adapter)
        return {
            "fast_path": True,
            "llm_calls": 0,
            "latency_ms": round((time.perf_counter() - t0) * 1000.0, 3),
            "discovery": disc,
            "selection": sel,
        }

    def identify_vehicle(
        self,
        vehicle_text: str = "",
        brand: str = "",
        year: Optional[int] = None,
        vin: str = "",
    ) -> Dict[str, Any]:
        t0 = time.perf_counter()
        vin_info = vin_service.decode(vin) if vin else None
        plan = protocol_engine.resolve_vehicle_diagnostic_plan(
            vehicle_text=vehicle_text,
            brand=brand,
            year=year,
            vin=vin,
        )
        adapter_rec = protocol_engine.recommend_adapter(plan)
        return {
            "fast_path": True,
            "llm_calls": 0,
            "latency_ms": round((time.perf_counter() - t0) * 1000.0, 3),
            "vin_decoded": vin_info,
            "vehicle_plan": plan,
            "adapter_recommendation": adapter_rec,
        }

    def select_protocol_and_pin(
        self,
        protocol: str,
        obd_pin: int = 7,
        device_family: Optional[str] = None,
        tx_id: str = "7E0",
        rx_id: str = "7E8",
    ) -> Dict[str, Any]:
        t0 = time.perf_counter()
        fam = device_family
        if not fam:
            status = vci_manager.get_status()
            active = status.get("active_adapter") or {}
            fam = active.get("family") or "vlinker_mc_plus"
        cap = capability_registry.check_capability(fam, protocol, obd_pin)
        init_plan = protocol_engine.build_vlinker_init_plan(protocol, tx_id=tx_id, rx_id=rx_id)
        return {
            "fast_path": True,
            "llm_calls": 0,
            "latency_ms": round((time.perf_counter() - t0) * 1000.0, 3),
            "capability_check": cap,
            "init_plan": init_plan.to_dict(),
        }

    def init_communication(
        self,
        adapter_id: str = "auto",
        protocol: str = "ISO_15765_4_CAN_11B_500K",
        obd_pin: int = 7,
        tx_id: str = "7E0",
        rx_id: str = "7E8",
    ) -> Dict[str, Any]:
        t0 = time.perf_counter()
        if adapter_id and adapter_id != "auto":
            sel = vci_manager.select_vci(adapter_id)
            if not sel.get("ok"):
                return {**sel, "fast_path": True, "llm_calls": 0}
        adapter = vci_manager.get_active_adapter()
        ready = comm_session_manager.ensure_ready(
            adapter=adapter,
            protocol=protocol,
            obd_pin=obd_pin,
            tx_id=tx_id,
            rx_id=rx_id,
        )
        return {
            "fast_path": True,
            "llm_calls": 0,
            "latency_ms": round((time.perf_counter() - t0) * 1000.0, 3),
            **ready,
        }

    def read_vin(self, tx_id: str = "7E0", rx_id: str = "7E8", protocol: Optional[str] = None, obd_pin: int = 7) -> Dict[str, Any]:
        adapter = vci_manager.get_active_adapter()
        return comm_session_manager.execute_with_recovery(
            adapter=adapter,
            fn=lambda: adapter.read_vin(tx_id=tx_id, rx_id=rx_id),
            command_label="0902",
            protocol=protocol,
            obd_pin=obd_pin,
            tx_id=tx_id,
            rx_id=rx_id,
        )

    def read_dtcs(self, tx_id: str = "7E0", rx_id: str = "7E8", protocol: Optional[str] = None, obd_pin: int = 7) -> Dict[str, Any]:
        adapter = vci_manager.get_active_adapter()
        res = comm_session_manager.execute_with_recovery(
            adapter=adapter,
            fn=lambda: adapter.read_dtcs(tx_id=tx_id, rx_id=rx_id),
            command_label="03",
            protocol=protocol,
            obd_pin=obd_pin,
            tx_id=tx_id,
            rx_id=rx_id,
        )
        if res.get("ok"):
            res["dtcs_enriched"] = [knowledge_engine.lookup_dtc(d) for d in res.get("dtcs", [])]
        return res

    def read_pid(self, pid_hex: str, tx_id: str = "7E0", rx_id: str = "7E8", protocol: Optional[str] = None, obd_pin: int = 7) -> Dict[str, Any]:
        adapter = vci_manager.get_active_adapter()
        return comm_session_manager.execute_with_recovery(
            adapter=adapter,
            fn=lambda: adapter.read_pid(pid_hex, tx_id=tx_id, rx_id=rx_id),
            command_label=f"PID:{pid_hex}",
            protocol=protocol,
            obd_pin=obd_pin,
            tx_id=tx_id,
            rx_id=rx_id,
        )

    def read_did(
        self,
        did_hex: str,
        tx_id: str = "7E0",
        rx_id: str = "7E8",
        protocol: Optional[str] = None,
        obd_pin: int = 7,
    ) -> Dict[str, Any]:
        clean = did_hex.strip().upper().replace(" ", "")
        payload = clean if clean.startswith(("22", "21", "1A")) else f"22{clean}"
        allowed, reason = safety_guard.validate_command_safety(payload, protocol=protocol or "UDS", module_id=tx_id)
        if not allowed:
            return {"ok": False, "error_code": "SAFETY_BLOCKED", "error": reason}
        adapter = vci_manager.get_active_adapter()
        return comm_session_manager.execute_with_recovery(
            adapter=adapter,
            fn=lambda: adapter.transact_readonly(payload, tx_id=tx_id, rx_id=rx_id),
            command_label=f"DID:{payload}",
            protocol=protocol,
            obd_pin=obd_pin,
            tx_id=tx_id,
            rx_id=rx_id,
        )

    def decode_response(self, kind: str, raw_hex: str, pid: str = "") -> Dict[str, Any]:
        t0 = time.perf_counter()
        raw_bytes = bytes.fromhex(raw_hex.strip().replace(" ", ""))
        k = kind.strip().lower()
        if k == "pid":
            data_list = list(raw_bytes)
            if len(data_list) >= 2 and data_list[0] == 0x41:
                data_list = data_list[2:]
            decoded = protocol_engine.decode_obd_pid(pid, data_list)
        elif k == "dtc":
            codes = decode_obd2_dtcs(raw_bytes)
            decoded = {"dtcs": [knowledge_engine.lookup_dtc(c) for c in codes]}
        elif k == "vin":
            decoded = {"vin": decode_vin_bytes(raw_bytes)}
        else:
            decoded = {"raw_hex": raw_bytes.hex(" ").upper()}
        return {
            "fast_path": True,
            "llm_calls": 0,
            "latency_ms": round((time.perf_counter() - t0) * 1000.0, 3),
            "decoded": decoded,
        }

    def lookup_knowledge(
        self,
        query: Optional[str] = None,
        dtc: Optional[str] = None,
        vehicle: Optional[str] = None,
        pid_did: Optional[str] = None,
    ) -> Dict[str, Any]:
        from app.core.knowledge_core import knowledge_core

        t0 = time.perf_counter()
        if dtc and not query:
            res = {
                "dtc": knowledge_core.query_dtc(dtc),
                "playbooks": knowledge_core.query_playbooks(dtc=dtc).get("playbooks", []),
                "cascades": knowledge_core.correlate_cascade([dtc]).get("cascades", []),
                "cases": knowledge_engine.search_cases(dtc=dtc),
            }
        elif query:
            res = {
                "fts": knowledge_core.search_fts(query),
                "in_memory": knowledge_engine.search_all(query),
            }
        elif pid_did:
            res = {
                "parameters": knowledge_core.query_parameters(identifier=pid_did),
                "cases": knowledge_engine.search_cases(pid_did=pid_did),
            }
        else:
            res = {
                "vehicles": knowledge_core.query_vehicles(manufacturer=vehicle) if vehicle else {},
                "cases": knowledge_engine.search_cases(vehicle=vehicle, pid_did=pid_did),
            }
        return {
            "fast_path": True,
            "llm_calls": 0,
            "latency_ms": round((time.perf_counter() - t0) * 1000.0, 3),
            "result": res,
        }

    async def select_procedure_and_diagnose(
        self,
        session_id: str,
        vehicle_profile: str = "generic",
        symptoms: Optional[List[str]] = None,
        dtcs: Optional[List[str]] = None,
        can_telemetry: Optional[Dict[str, Any]] = None,
        scope_telemetry: Optional[Dict[str, Any]] = None,
        uds_dids: Optional[Dict[str, Any]] = None,
        persist_to_ledger: bool = False,
    ) -> Dict[str, Any]:
        from app.core.diagnostic_engine import epistemic_diagnostic_engine

        t0 = time.perf_counter()
        report = await epistemic_diagnostic_engine.analyze_and_record(
            session_id=session_id,
            vehicle_profile=vehicle_profile,
            symptoms=symptoms,
            dtcs=dtcs,
            can_telemetry=can_telemetry,
            scope_telemetry=scope_telemetry,
            uds_dids=uds_dids,
            persist_to_ledger=persist_to_ledger,
        )
        return {
            "fast_path": True,
            "llm_calls": 0,
            "latency_ms": round((time.perf_counter() - t0) * 1000.0, 3),
            "report": report,
        }


fast_engine = FastExecutionEngine()
