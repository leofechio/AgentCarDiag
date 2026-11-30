"""
knowledge_engine.py — Structured Automotive Field Knowledge Engine & Relational Graph
AgentCarDiag Core Engineering Platform (Etapas 2, 4 & 5)
"""

from __future__ import annotations

import json
import logging
from pathlib import Path
from typing import Any, Dict, List, Optional

from app.config import DTC_DATABASE_PATH

logger = logging.getLogger("cardiag.core.knowledge_engine")

DATA_DIR = Path(__file__).resolve().parent.parent / "data"
FIELD_CASES_PATH = DATA_DIR / "field_cases_knowledge.json"
OEM_KNOWLEDGE_PATH = DATA_DIR / "oem_knowledge.json"


class KnowledgeEngine:
    """
    Indexes and correlates:
    - The 10 real field cases (anonymized, structured fixtures in field_cases_knowledge.json)
    - OEM system parameters (oem_knowledge.json)
    - Local 2060+ DTC dictionary (dtc_database.json)
    - Causal relationships between Vehicles, Modules, Protocols, DTCs (Root vs Cascade), PIDs, DIDs, Symptoms, and Procedures.
    """

    def __init__(self) -> None:
        self.cases_doc: Dict[str, Any] = {}
        self.cases: List[Dict[str, Any]] = []
        self.oem_knowledge: Dict[str, Any] = {}
        self.dtc_dict: Dict[str, str] = {}
        self.reload()

    def reload(self) -> None:
        if FIELD_CASES_PATH.exists():
            self.cases_doc = json.loads(FIELD_CASES_PATH.read_text(encoding="utf-8"))
            self.cases = self.cases_doc.get("cases", [])
        if OEM_KNOWLEDGE_PATH.exists():
            self.oem_knowledge = json.loads(OEM_KNOWLEDGE_PATH.read_text(encoding="utf-8"))
        if DTC_DATABASE_PATH.exists():
            try:
                self.dtc_dict = json.loads(DTC_DATABASE_PATH.read_text(encoding="utf-8"))
            except Exception:
                self.dtc_dict = {}

    def list_cases(self) -> List[Dict[str, Any]]:
        return self.cases

    def get_case(self, case_id_or_slug: str) -> Optional[Dict[str, Any]]:
        target = case_id_or_slug.strip().lower()
        for c in self.cases:
            if c.get("case_id", "").lower() == target or c.get("slug", "").lower() == target:
                return c
        return None

    def search_cases(
        self,
        vehicle: Optional[str] = None,
        module: Optional[str] = None,
        dtc: Optional[str] = None,
        protocol: Optional[str] = None,
        symptom: Optional[str] = None,
        procedure: Optional[str] = None,
        pid_did: Optional[str] = None,
        query: Optional[str] = None,
    ) -> List[Dict[str, Any]]:
        """
        Multi-criteria search across all 10 structured field cases by:
        vehicle, module, DTC, protocol, symptom, procedure, PID/DID, or free query.
        """
        results: List[Dict[str, Any]] = []
        for c in self.cases:
            if vehicle:
                v_blob = json.dumps(c.get("vehicle", {}), ensure_ascii=False).lower() + " " + c.get("title", "").lower()
                if vehicle.strip().lower() not in v_blob:
                    continue

            if module:
                m_blob = json.dumps(c.get("modules", []), ensure_ascii=False).lower()
                if module.strip().lower() not in m_blob:
                    continue

            if dtc:
                d_clean = dtc.strip().lower().replace(" ", "")
                d_blob = json.dumps(c.get("dtcs", []), ensure_ascii=False).lower().replace(" ", "")
                if d_clean not in d_blob:
                    continue

            if protocol:
                p_clean = protocol.strip().lower()
                p_blob = " ".join(c.get("protocols", [])).lower() + " " + json.dumps(c.get("modules", [])).lower()
                if p_clean not in p_blob:
                    continue

            if symptom:
                s_clean = symptom.strip().lower()
                s_blob = " ".join(c.get("symptoms", [])).lower() + " " + c.get("title", "").lower()
                if s_clean not in s_blob:
                    continue

            if procedure:
                pr_clean = procedure.strip().lower()
                pr_blob = (
                    c.get("procedure", "").lower()
                    + " "
                    + json.dumps(c.get("epistemic_chain", {}), ensure_ascii=False).lower()
                )
                if pr_clean not in pr_blob:
                    continue

            if pid_did:
                pd_clean = pid_did.strip().lower().replace(" ", "")
                pd_blob = json.dumps(c.get("pids_and_dids", []), ensure_ascii=False).lower().replace(" ", "")
                if pd_clean not in pd_blob:
                    continue

            if query:
                q_clean = query.strip().lower()
                full_blob = json.dumps(c, ensure_ascii=False).lower()
                if q_clean not in full_blob:
                    continue

            results.append(c)

        return results

    def build_relational_graph(self) -> Dict[str, Any]:
        """
        Constructs the knowledge graph linking:
        Modules <-> DTCs (Root vs Cascade) <-> PIDs/DIDs <-> Symptoms <-> Discriminatory Tests.
        """
        nodes: Dict[str, Dict[str, Any]] = {}
        edges: List[Dict[str, str]] = []

        for c in self.cases:
            cid = c["case_id"]
            veh = c.get("vehicle", {})
            v_label = f"{veh.get('brand', '')} {veh.get('model', '')}".strip()
            nodes[cid] = {"id": cid, "type": "CASE", "label": c["title"], "vehicle": v_label}

            for m in c.get("modules", []):
                m_id = f"MOD:{m.get('role')}:{m.get('part_number') or m.get('name')}"
                nodes[m_id] = {
                    "id": m_id,
                    "type": "MODULE",
                    "role": m.get("role"),
                    "name": m.get("name"),
                    "tx_id": m.get("tx_id"),
                    "rx_id": m.get("rx_id"),
                    "obd_pin": m.get("obd_pin", 7),
                }
                edges.append({"from": cid, "to": m_id, "relation": "HAS_MODULE"})

            for d in c.get("dtcs", []):
                d_code = d["code"]
                d_id = f"DTC:{d_code}"
                nodes[d_id] = {
                    "id": d_id,
                    "type": "DTC",
                    "code": d_code,
                    "is_root": d.get("is_root", True),
                    "description": d.get("description", ""),
                }
                edges.append({"from": cid, "to": d_id, "relation": "REPORTS_DTC"})
                if d.get("caused_by"):
                    edges.append(
                        {
                            "from": f"DTC:{d['caused_by']}",
                            "to": d_id,
                            "relation": "CAUSES_CASCADE_DTC",
                        }
                    )

            for pd in c.get("pids_and_dids", []):
                pd_id = f"{pd['type']}:{pd['id']}"
                nodes[pd_id] = {
                    "id": pd_id,
                    "type": pd["type"],
                    "code": pd["id"],
                    "name": pd.get("name", ""),
                    "reference_value": pd.get("reference_value", ""),
                }
                edges.append({"from": cid, "to": pd_id, "relation": "MEASURES_PARAMETER"})

        return {
            "total_cases": len(self.cases),
            "nodes_count": len(nodes),
            "edges_count": len(edges),
            "nodes": list(nodes.values()),
            "edges": edges,
        }

    def correlate_telemetry(
        self,
        dtcs: Optional[List[str]] = None,
        pids_dids: Optional[Dict[str, Any]] = None,
        symptoms: Optional[List[str]] = None,
        vehicle_hint: Optional[str] = None,
    ) -> List[Dict[str, Any]]:
        """
        Scores and ranks real field cases that match the active diagnostic evidence.
        """
        dtc_set = {d.strip().upper().split("(", 1)[0] for d in (dtcs or []) if d}
        pid_keys = {k.strip().upper().replace(" ", "") for k in (pids_dids or {}).keys()}
        sym_tokens = [s.strip().lower() for s in (symptoms or []) if s]
        v_hint = (vehicle_hint or "").strip().lower()

        scored: List[Dict[str, Any]] = []
        for c in self.cases:
            score = 0.0
            matched_reasons: List[str] = []

            if v_hint:
                v_blob = json.dumps(c.get("vehicle", {}), ensure_ascii=False).lower()
                if v_hint in v_blob:
                    score += 20.0
                    matched_reasons.append(f"Veículo compatível ({c['vehicle'].get('model')})")

            case_dtcs = {d["code"].upper() for d in c.get("dtcs", [])}
            case_dtcs_base = {d.split("-")[0] for d in case_dtcs}
            for user_dtc in dtc_set:
                u_base = user_dtc.split("-")[0]
                if user_dtc in case_dtcs or u_base in case_dtcs_base:
                    score += 35.0
                    matched_reasons.append(f"DTC coincidente: {user_dtc}")

            case_pids = {pd["id"].upper().replace(" ", "") for pd in c.get("pids_and_dids", [])}
            for pk in pid_keys:
                if any(pk in cp or cp in pk for cp in case_pids):
                    score += 10.0
                    matched_reasons.append(f"Parâmetro PID/DID correlacionado: {pk}")

            case_sym_blob = " ".join(c.get("symptoms", [])).lower() + " " + c.get("title", "").lower()
            for st in sym_tokens:
                if st in case_sym_blob:
                    score += 15.0
                    matched_reasons.append(f"Sintoma correlacionado: '{st}'")

            if score > 0:
                scored.append(
                    {
                        "case_id": c["case_id"],
                        "slug": c["slug"],
                        "title": c["title"],
                        "vehicle": c["vehicle"],
                        "match_score": round(score, 1),
                        "matched_reasons": matched_reasons,
                        "epistemic_chain": c["epistemic_chain"],
                        "procedure": c["procedure"],
                    }
                )

        scored.sort(key=lambda x: x["match_score"], reverse=True)
        return scored


knowledge_engine = KnowledgeEngine()
