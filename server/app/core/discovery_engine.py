"""
discovery_engine.py — Autonomous Discovery, Web Research, Experiment Planner & Intelligent Fallback
Handles unknown diagnostic scenarios without contaminating validated knowledge:
1. Identify knowledge gaps precisely against AutomotiveKnowledgeCore.
2. Research external technical documentation scoped to Vehicle + ECU + Variant.
3. Plan safe, read-only-first experimental procedures.
4. Execute intelligent hardware/protocol fallbacks without repeating identical failures.
"""

from __future__ import annotations

from dataclasses import dataclass, field, asdict
from datetime import datetime, timezone
import json
import logging
import sqlite3
import urllib.parse
import urllib.request
import uuid
from typing import Any, Callable, Dict, List, Optional

from app.core.device_manager import capability_registry, safety_guard
from app.core.knowledge_core import knowledge_core
from app.core.observability import observability
from app.core.protocol_engine import protocol_engine

logger = logging.getLogger("cardiag.core.discovery_engine")

DISCOVERY_SCHEMA_SQL = """
CREATE TABLE IF NOT EXISTS research_records (
    research_id TEXT PRIMARY KEY,
    query TEXT NOT NULL,
    vehicle_scope TEXT DEFAULT '',
    ecu_scope TEXT DEFAULT '',
    url TEXT NOT NULL,
    title TEXT NOT NULL,
    snippet TEXT NOT NULL,
    origin TEXT NOT NULL,
    fetched_at TEXT NOT NULL,
    validation_status TEXT NOT NULL DEFAULT 'DOCUMENTED'
);
CREATE INDEX IF NOT EXISTS idx_research_scope ON research_records(vehicle_scope, ecu_scope);
"""


@dataclass
class ExperimentPlan:
    experiment_id: str
    objective: str
    hypothesis: str
    preconditions: List[str]
    equipment: str
    risk_level: str  # LOW_READ_ONLY | MEDIUM_SESSION | HIGH_AUTH_REQUIRED
    operations: List[Dict[str, Any]]
    expected_responses: List[str]
    success_criteria: str
    abort_criteria: str
    required_evidence: List[str]
    requires_authorization: bool = False
    created_at: str = field(default_factory=lambda: datetime.now(timezone.utc).isoformat())

    def to_dict(self) -> Dict[str, Any]:
        return asdict(self)


class WebResearchClient:
    """
    Scoped external technical research client.
    - Scopes queries by Vehicle (brand, model, year, generation) & ECU variant.
    - Stores URL, title, timestamp, snippet, and origin in SQLite.
    - Marks external findings strictly as DOCUMENTED (never auto-VERIFIED).
    - Respects access restrictions (no paywall/CAPTCHA bypass).
    """

    def __init__(self, fetcher: Optional[Callable[[str], str]] = None) -> None:
        self._fetcher = fetcher
        self._ensure_schema()

    def _ensure_schema(self) -> None:
        with knowledge_core._connect() as conn:
            conn.executescript(DISCOVERY_SCHEMA_SQL)
            conn.commit()

    def build_scoped_query(
        self,
        topic: str,
        brand: str = "",
        model: str = "",
        year: Optional[int] = None,
        ecu: str = "",
    ) -> str:
        parts = [p.strip() for p in (brand, model, str(year) if year else "", ecu, topic) if p and str(p).strip()]
        return " ".join(parts)

    def search_and_store(
        self,
        topic: str,
        brand: str = "",
        model: str = "",
        year: Optional[int] = None,
        ecu: str = "",
        session_id: str = "default",
    ) -> Dict[str, Any]:
        scoped_q = self.build_scoped_query(topic, brand=brand, model=model, year=year, ecu=ecu)
        vehicle_scope = f"{brand} {model} {year or ''}".strip()
        observability.set_phase(session_id, "WEB_RESEARCH", f"Pesquisa externa: {scoped_q}")

        results: List[Dict[str, Any]] = []
        now = datetime.now(timezone.utc).isoformat()
        try:
            encoded = urllib.parse.quote_plus(scoped_q)
            api_url = f"https://api.duckduckgo.com/?q={encoded}&format=json&no_html=1&skip_disambig=1"
            if self._fetcher:
                raw_body = self._fetcher(api_url)
            else:
                req = urllib.request.Request(api_url, headers={"User-Agent": "AgentCarDiag-Research/1.0"})
                with urllib.request.urlopen(req, timeout=8.0) as resp:
                    raw_body = resp.read().decode("utf-8", errors="ignore")

            doc = json.loads(raw_body)
            if doc.get("AbstractText") and doc.get("AbstractURL"):
                results.append({
                    "url": doc["AbstractURL"],
                    "title": doc.get("Heading") or scoped_q,
                    "snippet": doc["AbstractText"][:500],
                    "origin": doc.get("AbstractSource") or "DuckDuckGo Instant",
                })
            for rel in doc.get("RelatedTopics", [])[:5]:
                if isinstance(rel, dict) and rel.get("FirstURL") and rel.get("Text"):
                    results.append({
                        "url": rel["FirstURL"],
                        "title": rel["Text"].split(" - ")[0][:120],
                        "snippet": rel["Text"][:500],
                        "origin": "DuckDuckGo Related",
                    })
        except Exception as exc:
            logger.warning(f"[WebResearch] External research error for '{scoped_q}': {exc}")
            return {
                "ok": False,
                "query": scoped_q,
                "vehicle_scope": vehicle_scope,
                "ecu_scope": ecu,
                "error": str(exc),
                "records": [],
            }

        stored: List[Dict[str, Any]] = []
        with knowledge_core._connect() as conn:
            for item in results:
                rid = f"RES-{uuid.uuid4().hex[:10]}"
                rec = {
                    "research_id": rid,
                    "query": scoped_q,
                    "vehicle_scope": vehicle_scope,
                    "ecu_scope": ecu,
                    "url": item["url"],
                    "title": item["title"],
                    "snippet": item["snippet"],
                    "origin": item["origin"],
                    "fetched_at": now,
                    "validation_status": "DOCUMENTED",
                }
                conn.execute(
                    "INSERT OR REPLACE INTO research_records VALUES (?,?,?,?,?,?,?,?,?,?)",
                    tuple(rec.values()),
                )
                stored.append(rec)
                observability.record_research_source(session_id, rec)
            conn.commit()

        return {
            "ok": True,
            "query": scoped_q,
            "vehicle_scope": vehicle_scope,
            "ecu_scope": ecu,
            "count": len(stored),
            "records": stored,
        }


class ExperimentPlanner:
    """Creates safe, read-only-first experimental diagnostic plans when no known playbook exists."""

    def create_plan(
        self,
        objective: str,
        hypothesis: str,
        equipment: str = "vLinker MC+ / DBScar VII",
        proposed_commands: Optional[List[str]] = None,
        preconditions: Optional[List[str]] = None,
        expected_responses: Optional[List[str]] = None,
        session_id: str = "default",
    ) -> ExperimentPlan:
        cmds = proposed_commands or ["09 02", "03", "19 02 FF"]
        evaluated_ops: List[Dict[str, Any]] = []
        requires_auth = False

        for c in cmds:
            dec = safety_guard.evaluate_command(c, context="EXPERIMENT_PLAN")
            if not dec.allowed:
                requires_auth = True
            evaluated_ops.append({
                "command": c,
                "allowed_readonly": dec.allowed,
                "classification": dec.classification,
                "potential_effect": dec.potential_effect,
                "requires_authorization": dec.requires_authorization,
            })

        risk = "HIGH_AUTH_REQUIRED" if requires_auth else "LOW_READ_ONLY"
        plan = ExperimentPlan(
            experiment_id=f"EXP-{uuid.uuid4().hex[:8].upper()}",
            objective=objective,
            hypothesis=hypothesis,
            preconditions=preconditions or ["Ignição ON, tensão bateria >= 12.0V", "Filtro físico CAN/K-Line configurado"],
            equipment=equipment,
            risk_level=risk,
            operations=evaluated_ops,
            expected_responses=expected_responses or ["Resposta positiva UDS/OBD sem NRC destrutivo"],
            success_criteria="Resposta decodificada confirma ou refuta a hipótese com evidência bruta HEX.",
            abort_criteria="Tensão < 11.5V, NRC crítico repetido ou falha física de barramento.",
            required_evidence=["command_sent", "raw_response_hex", "protocol", "obd_pin", "latency_ms"],
            requires_authorization=requires_auth,
        )
        observability.record_hypothesis(session_id, {"experiment_id": plan.experiment_id, "hypothesis": hypothesis, "risk": risk})
        return plan


class IntelligentFallbackEngine:
    """
    Analyzes VCI/protocol failures (voltage, pin, hardware capability, addressing, init)
    and selects a technically justified alternative without repeating identical failures.
    """

    def analyze_failure(
        self,
        failed_vci: str,
        failed_protocol: str,
        obd_pin: int = 7,
        battery_voltage: Optional[float] = None,
        error_reason: str = "",
        vehicle_plan: Optional[Dict[str, Any]] = None,
        attempted_paths: Optional[List[str]] = None,
    ) -> Dict[str, Any]:
        attempted = set(attempted_paths or [])
        attempted.add(f"{failed_vci}:{failed_protocol}:pin{obd_pin}")

        # 1. Power supply check first (never blame protocol if Vbat < 11.5V)
        if battery_voltage is not None and battery_voltage < 11.5:
            return {
                "cause_category": "LOW_BATTERY_VOLTAGE",
                "protocol_declared_incompatible": False,
                "reason": f"Tensão da bateria em {battery_voltage}V (< 11.5V). Impossível concluir incompatibilidade de protocolo sem alimentação estável.",
                "recommended_action": "Conectar estabilizador/carregador automotivo (>= 12.5V) no veículo antes de repetir o handshake.",
                "next_vci": failed_vci,
                "next_protocol": failed_protocol,
                "next_pin": obd_pin,
            }

        # 2. DBScar VII cold-boot standby 67 04 / 21 01 -> 0x00
        if "67 04" in error_reason or "AUTH" in error_reason.upper() or "STANDBY" in error_reason.upper():
            return {
                "cause_category": "VCI_COLD_BOOT_STANDBY",
                "protocol_declared_incompatible": False,
                "reason": "DBScar VII em standby cold-boot (21 01 -> 0x00 / 67 04) por ausência de 12V no Pino 16.",
                "recommended_action": "Realizar warm-handoff com 12V no conector OBD-II ou usar vLinker MC+ para CAN/Pino 7.",
                "next_vci": "vlinker_ble" if "vlinker_ble:CAN" not in attempted else failed_vci,
                "next_protocol": failed_protocol,
                "next_pin": obd_pin,
            }

        # 3. Hardware capability & K-Line mux pin check
        fam = "vlinker_mc_plus" if "vlinker" in failed_vci.lower() else ("launch_dbscar_vii" if "dbscar" in failed_vci.lower() else "esp32s3_scanner")
        cap = capability_registry.check_capability(fam, failed_protocol, obd_pin=obd_pin)
        if not cap.get("supported"):
            return {
                "cause_category": "HARDWARE_PIN_LIMITATION",
                "protocol_declared_incompatible": False,
                "reason": cap.get("reason", "Hardware sem suporte ao pino/protocolo."),
                "recommended_action": "Alternar para Launch DBScar VII (multiplexador físico 60 1E).",
                "next_vci": "dbscar7_usb",
                "next_protocol": failed_protocol,
                "next_pin": obd_pin,
            }

        # 4. Documented protocol fallback chain (never repeat identical attempt)
        candidates: List[Dict[str, Any]] = []
        if vehicle_plan and vehicle_plan.get("protocol_priority"):
            for p in vehicle_plan["protocol_priority"]:
                candidates.append({"vci": failed_vci, "protocol": p, "pin": obd_pin})
        candidates.extend([
            {"vci": failed_vci, "protocol": "ISO_15765_4_CAN_11B_500K", "pin": 6},
            {"vci": failed_vci, "protocol": "ISO_14230_4_KWP_FAST", "pin": 7},
            {"vci": failed_vci, "protocol": "ISO_14230_4_KWP_5BAUD", "pin": 7},
            {"vci": failed_vci, "protocol": "ISO_9141_2_5BAUD", "pin": 7},
            {"vci": "dbscar7_usb", "protocol": failed_protocol, "pin": obd_pin},
        ])

        for cand in candidates:
            sig = f"{cand['vci']}:{cand['protocol']}:pin{cand['pin']}"
            if sig not in attempted:
                return {
                    "cause_category": "PROTOCOL_OR_INIT_FALLBACK",
                    "protocol_declared_incompatible": False,
                    "reason": f"Falha em {failed_vci}/{failed_protocol} (Pino {obd_pin}): {error_reason or 'Sem resposta'}.",
                    "recommended_action": f"Tentar alternativa documentada: {cand['vci']} com {cand['protocol']} no Pino {cand['pin']}.",
                    "next_vci": cand["vci"],
                    "next_protocol": cand["protocol"],
                    "next_pin": cand["pin"],
                }

        return {
            "cause_category": "EXHAUSTED_SAFE_ALTERNATIVES",
            "protocol_declared_incompatible": False,
            "reason": "Todas as alternativas documentadas já foram tentadas. Necessária verificação física de barramento/alimentação com Hantek 1008C.",
            "recommended_action": "Verificar sinais CAN-H/CAN-L (Pinos 6/14) ou K-Line (Pino 7) com osciloscópio Hantek 1008C.",
            "next_vci": "hantek_1008c",
            "next_protocol": "HANTEK_1008C_RAW_ADC_BURST",
            "next_pin": obd_pin,
        }


class DiscoveryEngine:
    """Orchestrates gap detection -> local check -> external research -> experiment planning."""

    def __init__(self, research_client: Optional[WebResearchClient] = None) -> None:
        self.research = research_client or WebResearchClient()
        self.planner = ExperimentPlanner()
        self.fallback = IntelligentFallbackEngine()

    def identify_knowledge_gap(
        self,
        vehicle_text: str = "",
        brand: str = "",
        year: Optional[int] = None,
        dtc: Optional[str] = None,
        ecu_name: Optional[str] = None,
        session_id: str = "default",
    ) -> Dict[str, Any]:
        observability.set_phase(session_id, "DISCOVERY", "Identificação de lacunas locais")
        plan = protocol_engine.resolve_vehicle_diagnostic_plan(vehicle_text=vehicle_text, brand=brand, year=year)
        observability.record_knowledge_query(session_id, f"resolve_vehicle({vehicle_text or brand})")

        missing: List[str] = []
        if not plan.get("resolved"):
            missing.append("vehicle_brand_or_architecture")
        if not plan.get("modules"):
            missing.append("ecu_tx_rx_addresses")

        dtc_info = None
        if dtc:
            dtc_info = knowledge_core.query_dtc(dtc)
            observability.record_knowledge_query(session_id, f"query_dtc({dtc})")
            if not dtc_info.get("found"):
                missing.append(f"dtc_definition:{dtc}")
            if not dtc_info.get("proven_causes"):
                missing.append(f"dtc_proven_causes:{dtc}")

        ecu_info = None
        if ecu_name:
            ecu_info = knowledge_core.query_ecus(ecu_name=ecu_name)
            observability.record_knowledge_query(session_id, f"query_ecus({ecu_name})")
            if ecu_info.get("count", 0) == 0:
                missing.append(f"ecu_profile:{ecu_name}")

        for gap in missing:
            observability.record_unknown(session_id, gap)

        return {
            "has_gaps": len(missing) > 0,
            "missing": missing,
            "vehicle_plan": plan,
            "dtc_info": dtc_info,
            "ecu_info": ecu_info,
        }


discovery_engine = DiscoveryEngine()
