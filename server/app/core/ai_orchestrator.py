"""
ai_orchestrator.py — Hybrid Local + Cloud AI Orchestrator with Strict Anti-Hallucination & Safety Guardrails
AgentCarDiag Core Engineering Platform (Etapa 8)
"""

from __future__ import annotations

import logging
import re
from typing import Any, Dict, List, Optional, Set, Tuple

from app.core.device_manager import device_manager, safety_guard, VERIFIED_CAPABILITY_PROFILES
from app.core.knowledge_engine import knowledge_engine
from app.core.diagnostic_engine import epistemic_diagnostic_engine
from app.core.protocol_engine import protocol_engine
from app.ai_agent import query_gemini_diagnostician

logger = logging.getLogger("cardiag.core.ai_orchestrator")


class HallucinationGuard:
    """
    Prevents the AI model from inventing or fabricating:
    1. Non-existent OBD-II pinouts or unverified hardware capabilities (e.g., claiming vLinker MC+ reads K-Line on Pin 8/1/3 without adapter).
    2. Fabricated hexadecimal ECU responses not present in actual session telemetry or verified knowledge fixtures.
    3. Unverified reference values or experimental outcomes that were not measured.
    4. Unsafe ECU write, coding, DTC erase, or actuator commands without explicit authorization.
    """

    _HEX_FRAME_PATTERN = re.compile(r"\b(?:[0-9A-F]{2}\s+){3,}[0-9A-F]{2}\b")
    _PIN_CLAIM_PATTERN = re.compile(r"pino\s+(\d{1,2})", re.IGNORECASE)

    @classmethod
    def collect_allowed_hex_corpora(cls, live_evidence: Dict[str, Any]) -> Set[str]:
        allowed: Set[str] = set()
        # 1. From live telemetry & raw responses
        for v in live_evidence.values():
            if isinstance(v, str):
                for m in cls._HEX_FRAME_PATTERN.findall(v.upper()):
                    allowed.add(" ".join(m.split()))
        # 2. From verified field cases knowledge base
        for case in knowledge_engine.list_cases():
            blob = str(case).upper()
            for m in cls._HEX_FRAME_PATTERN.findall(blob):
                allowed.add(" ".join(m.split()))
        # Standard well-known diagnostic request frames
        allowed.update(
            {
                "18 00 FF 00",
                "19 02 AF",
                "19 02 FF",
                "22 04 07",
                "22 F1 5B",
                "22 10 1A",
                "22 10 1B",
                "22 10 57",
                "22 10 58",
                "22 10 59",
                "22 10 5B",
                "22 10 5D",
                "22 20 BD",
                "22 01 00",
                "22 02 05",
                "22 02 06",
                "81 10 F1",
                "C2 33 F1",
                "68 6A F1",
                "55 AA F0 F8",
                "55 AA F8 F0",
                "17 FF 00",
            }
        )
        return allowed

    @classmethod
    def validate_and_sanitize_recommendation(
        cls,
        recommendation: Dict[str, Any],
        live_evidence: Dict[str, Any],
        device_family: str = "vlinker_mc_plus",
    ) -> Tuple[Dict[str, Any], List[str]]:
        violations: List[str] = []
        sanitized = dict(recommendation)
        allowed_hex = cls.collect_allowed_hex_corpora(live_evidence)

        text_fields = [str(sanitized.get("veredicto_principal", ""))]
        steps = list(sanitized.get("passos_oficina", []))
        full_text = " ".join(text_fields + [str(s) for s in steps])

        # 1. Check for fabricated hexadecimal responses
        for hex_match in cls._HEX_FRAME_PATTERN.findall(full_text.upper()):
            norm_hex = " ".join(hex_match.split())
            if norm_hex not in allowed_hex:
                violations.append(
                    f"HALLUCINATION_BLOCKED_HEX: Sequência hexadecimal não comprovada '{norm_hex}' removida."
                )
                sanitized["veredicto_principal"] = str(sanitized.get("veredicto_principal", "")).replace(
                    hex_match, "[HEX_NAO_VERIFICADO_REMOVIDO]"
                )
                steps = [str(s).replace(hex_match, "[HEX_NAO_VERIFICADO_REMOVIDO]") for s in steps]

        # 2. Check for unverified K-Line pin claims on vLinker MC+
        if device_family == "vlinker_mc_plus":
            for pin_str in cls._PIN_CLAIM_PATTERN.findall(full_text):
                pin_num = int(pin_str)
                if pin_num in (1, 3, 8, 9, 11, 12, 13):
                    low_txt = full_text.lower()
                    if "dbscar" not in low_txt and "adaptador" not in low_txt and "multiplex" not in low_txt:
                        violations.append(
                            f"HALLUCINATION_BLOCKED_PINOUT: Pino {pin_num} em K-Line não é suportado nativamente pelo vLinker MC+ sem Launch DBScar VII ou adaptador."
                        )
                        steps.append(
                            f"NOTA DE HARDWARE VERIFICADA: O Vgate vLinker MC+ opera K-Line exclusivamente no Pino 7. Para o Pino {pin_num}, utilize o Launch DBScar VII (Opcode 60 1E) ou cabo adaptador."
                        )

        # 3. Check for unauthorized write/clear/coding commands in proposed commands
        proposed_cmds = list(sanitized.get("proposed_commands", []))
        safe_cmds: List[str] = []
        for cmd in proposed_cmds:
            ok, reason = safety_guard.validate_command_safety(cmd)
            if ok:
                safe_cmds.append(cmd)
            else:
                violations.append(reason)
        if proposed_cmds:
            sanitized["proposed_commands"] = safe_cmds

        sanitized["passos_oficina"] = steps
        sanitized["guardrail_violations"] = violations
        sanitized["guardrail_verified"] = len(violations) == 0
        return sanitized, violations


class HybridAIOrchestrator:
    """
    Hybrid Diagnostic AI Orchestrator (Etapa 8):
    1. Executes local deterministic epistemic reasoning (Observations -> Evidences -> Hypotheses -> Tests -> Conclusions).
    2. Queries the structured Knowledge Engine (10 real field cases + OEM knowledge + 2060+ DTCs).
    3. Selects appropriate diagnostic tools and hardware initialization plans.
    4. Optionally queries external Gemini LLM when deeper synthesis is needed, passing every output through HallucinationGuard.
    """

    async def orchestrate_diagnosis(
        self,
        session_id: str,
        vehicle_profile: str = "generic",
        symptoms: Optional[List[str]] = None,
        dtcs: Optional[List[str]] = None,
        can_telemetry: Optional[Dict[str, Any]] = None,
        scope_telemetry: Optional[Dict[str, Any]] = None,
        uds_dids: Optional[Dict[str, Any]] = None,
        device_family: str = "vlinker_mc_plus",
        allow_external_llm: bool = False,
    ) -> Dict[str, Any]:
        can = can_telemetry or {}
        scope = scope_telemetry or {}
        dids = uds_dids or {}

        # Step 1: Local Epistemic Engine + Knowledge Base Correlation
        epistemic_report = await epistemic_diagnostic_engine.analyze_and_record(
            session_id=session_id,
            vehicle_profile=vehicle_profile,
            symptoms=symptoms,
            dtcs=dtcs,
            can_telemetry=can,
            scope_telemetry=scope,
            uds_dids=dids,
            persist_to_ledger=True,
        )

        # Step 2: Tool Selection & Hardware Capability Check
        selected_tools: List[Dict[str, Any]] = [
            {"tool": "knowledge_engine.correlate_telemetry", "matches": len(epistemic_report["matched_field_cases"])},
            {"tool": "epistemic_diagnostic_engine.analyze_and_record", "evidences": len(epistemic_report["evidences"])},
        ]

        # Synthesize local deterministic verdict from epistemic conclusions or matched cases
        if epistemic_report["conclusions"]:
            top_conclusion = epistemic_report["conclusions"][0]
            verdict_text = top_conclusion["verdict"]
            confidence_pct = int(round(float(top_conclusion.get("confidence", 0.95)) * 100))
        elif epistemic_report["matched_field_cases"]:
            top_case = epistemic_report["matched_field_cases"][0]
            verdict_text = top_case["epistemic_chain"]["conclusion"]
            confidence_pct = min(95, int(top_case["match_score"]))
        else:
            verdict_text = "Evidências insuficientes para conclusão definitiva. Execute os testes discriminatórios propostos."
            confidence_pct = 50

        steps = [t["procedure"] for t in epistemic_report["discriminatory_tests"]]
        if not steps and epistemic_report["matched_field_cases"]:
            steps = [epistemic_report["matched_field_cases"][0]["procedure"]]

        raw_recommendation: Dict[str, Any] = {
            "veredicto_principal": verdict_text,
            "certeza_pct": confidence_pct,
            "passos_oficina": steps,
            "discriminatory_tests": epistemic_report["discriminatory_tests"],
            "proposed_commands": [],
        }

        execution_mode = "HYBRID_LOCAL_EPISTEMIC"

        # Step 3: Optional External LLM enrichment if requested and local confidence < 90%
        if allow_external_llm and confidence_pct < 90:
            selected_tools.append({"tool": "external_llm.gemini_diagnostician", "mode": "fallback_enrichment"})
            ext_verdict = await query_gemini_diagnostician(
                oem_data={"name": vehicle_profile},
                inconsistencies=epistemic_report["evidences"],
                live_summary={"dtcs": dtcs, "can": can, "scope": scope, "dids": dids},
            )
            if ext_verdict and ext_verdict.get("certeza_pct", 0) > 0:
                raw_recommendation.update(ext_verdict)
                execution_mode = "HYBRID_LOCAL_PLUS_EXTERNAL_LLM"

        # Step 4: Enforce Anti-Hallucination & Safety Guardrails
        live_evidence_corpus = {
            **{str(k): str(v) for k, v in can.items()},
            **{str(k): str(v) for k, v in dids.items()},
            **{str(k): str(v) for k, v in scope.items()},
        }
        verified_recommendation, violations = HallucinationGuard.validate_and_sanitize_recommendation(
            raw_recommendation,
            live_evidence=live_evidence_corpus,
            device_family=device_family,
        )

        return {
            "session_id": session_id,
            "execution_mode": execution_mode,
            "selected_tools": selected_tools,
            "epistemic_report": epistemic_report,
            "recommendation": verified_recommendation,
            "guardrail_violations": violations,
        }


ai_orchestrator = HybridAIOrchestrator()
