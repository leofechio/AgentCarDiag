"""
diagnostic_engine.py — Epistemic Automotive Reasoning Engine (Integrity-Hardened)
Strictly separates:
- DTCs found
- Symptoms reported
- Measurements received (with unit & plausibility validation; NEVER fabricated)
- Measurements calculated (NEVER computed on missing/invalid inputs)
- Diagnostic inferences
- Tests executed & test results
- Technical confirmations

Diagnostic States:
- UNASSESSED
- POSSIBLE
- SUPPORTED
- CONFIRMED (requires all technical criteria, valid measurements, provenance, unit/plausibility, consistency)
- REJECTED
- INSUFFICIENT_DATA
"""

from __future__ import annotations

import json
from dataclasses import dataclass, field, asdict
from typing import Any, Dict, List, Optional, Tuple

from app.core.knowledge_engine import knowledge_engine
from app.core.evidence_engine import evidence_engine


DIAGNOSTIC_STATES = {
    "UNASSESSED",
    "POSSIBLE",
    "SUPPORTED",
    "CONFIRMED",
    "REJECTED",
    "INSUFFICIENT_DATA",
}


def _extract_measurement(
    source: Dict[str, Any],
    keys: Tuple[str, ...],
    expected_unit: str,
    min_val: float,
    max_val: float,
    source_name: str,
) -> Dict[str, Any]:
    """
    Safely extracts and validates a numeric measurement without EVER inventing defaults.
    Supports plain numbers or {"value": ..., "unit": ..., "source": ...} dicts.
    """
    raw_val = None
    found_key = None
    explicit_unit = None
    origin = source_name

    for k in keys:
        if k in source and source[k] is not None:
            raw_val = source[k]
            found_key = k
            break

    if raw_val is None:
        return {
            "present": False,
            "status": "MISSING",
            "value": None,
            "unit": expected_unit,
            "key": keys[0],
            "source": origin,
            "reason": f"Medição '{keys[0]}' ausente.",
        }

    if isinstance(raw_val, dict):
        explicit_unit = raw_val.get("unit")
        origin = str(raw_val.get("source") or origin)
        raw_val = raw_val.get("value")
        if raw_val is None:
            return {
                "present": False,
                "status": "MISSING",
                "value": None,
                "unit": expected_unit,
                "key": found_key,
                "source": origin,
                "reason": f"Medição '{found_key}' sem valor.",
            }

    if isinstance(raw_val, bool):
        return {
            "present": True,
            "status": "INVALID",
            "value": None,
            "unit": expected_unit,
            "key": found_key,
            "source": origin,
            "reason": f"Valor booleano inválido para '{found_key}'.",
        }

    # Check unit compatibility if provided explicitly or embedded in string
    if explicit_unit is not None and str(explicit_unit).strip().lower() != expected_unit.lower():
        return {
            "present": True,
            "status": "UNIT_MISMATCH",
            "value": None,
            "unit": str(explicit_unit),
            "expected_unit": expected_unit,
            "key": found_key,
            "source": origin,
            "reason": f"Unidade incompatível em '{found_key}': recebido '{explicit_unit}', esperado '{expected_unit}'.",
        }

    try:
        num = float(raw_val)
    except (TypeError, ValueError):
        return {
            "present": True,
            "status": "INVALID",
            "value": None,
            "unit": expected_unit,
            "key": found_key,
            "source": origin,
            "reason": f"Valor não numérico/inválido em '{found_key}': {raw_val!r}.",
        }

    if num < min_val or num > max_val:
        return {
            "present": True,
            "status": "OUT_OF_RANGE",
            "value": num,
            "unit": expected_unit,
            "key": found_key,
            "source": origin,
            "reason": f"Valor {num} {expected_unit} em '{found_key}' fora da faixa plausível [{min_val}, {max_val}].",
        }

    return {
        "present": True,
        "status": "VALID",
        "value": num,
        "unit": expected_unit,
        "key": found_key,
        "source": origin,
        "reason": "OK",
    }


@dataclass
class EpistemicDiagnosisReport:
    session_id: str
    vehicle_profile: str
    dtcs_found: List[str] = field(default_factory=list)
    symptoms_reported: List[str] = field(default_factory=list)
    measurements_received: List[Dict[str, Any]] = field(default_factory=list)
    measurements_calculated: List[Dict[str, Any]] = field(default_factory=list)
    diagnostic_inferences: List[Dict[str, Any]] = field(default_factory=list)
    tests_executed: List[Dict[str, Any]] = field(default_factory=list)
    test_results: List[Dict[str, Any]] = field(default_factory=list)
    technical_confirmations: List[Dict[str, Any]] = field(default_factory=list)
    observations: List[Dict[str, Any]] = field(default_factory=list)
    evidences: List[Dict[str, Any]] = field(default_factory=list)
    hypotheses: List[Dict[str, Any]] = field(default_factory=list)
    discriminatory_tests: List[Dict[str, Any]] = field(default_factory=list)
    confirmations: List[Dict[str, Any]] = field(default_factory=list)
    conclusions: List[Dict[str, Any]] = field(default_factory=list)
    module_dtc_relations: List[Dict[str, Any]] = field(default_factory=list)
    matched_field_cases: List[Dict[str, Any]] = field(default_factory=list)
    diagnostic_state: str = "UNASSESSED"
    data_quality_issues: List[str] = field(default_factory=list)

    def to_dict(self) -> Dict[str, Any]:
        return asdict(self)


class EpistemicDiagnosticEngine:
    """
    Integrity-Hardened Automotive Diagnostic Reasoning Engine.
    - Never fabricates default measurements.
    - Never performs calculations on missing/invalid measurements.
    - Never confirms a fault solely from a DTC without required physical/telemetry criteria.
    """

    async def analyze_and_record(
        self,
        session_id: str,
        vehicle_profile: str = "generic",
        symptoms: Optional[List[str]] = None,
        dtcs: Optional[List[str]] = None,
        can_telemetry: Optional[Dict[str, Any]] = None,
        scope_telemetry: Optional[Dict[str, Any]] = None,
        uds_dids: Optional[Dict[str, Any]] = None,
        persist_to_ledger: bool = True,
    ) -> Dict[str, Any]:
        can = can_telemetry or {}
        scope = scope_telemetry or {}
        dids = uds_dids or {}
        raw_dtcs = list(dtcs or can.get("active_dtcs", []) or [])
        norm_dtcs = [d.strip().upper() for d in raw_dtcs if d]
        sym_list = list(symptoms or [])

        report = EpistemicDiagnosisReport(
            session_id=session_id,
            vehicle_profile=vehicle_profile,
            dtcs_found=norm_dtcs,
            symptoms_reported=sym_list,
        )

        # ── 1. OBSERVATIONS (Facts only: symptoms & DTCs) ────────────────────
        for s in sym_list:
            report.observations.append({"type": "SYMPTOM_REPORT", "description": s})
        if norm_dtcs:
            report.observations.append(
                {
                    "type": "INITIAL_DTC_SCAN",
                    "description": f"Códigos de falha detectados na varredura: {', '.join(norm_dtcs)}",
                    "dtcs": norm_dtcs,
                }
            )

        dtc_bases = {d.split("-")[0] for d in norm_dtcs}

        # ── Rule A: CAN Cascade P0016 + C12080/C12097 ────────────────────────
        if "P0016" in dtc_bases and ("C12080" in dtc_bases or "C12097" in dtc_bases):
            m_tooth = _extract_measurement(scope, ("tooth_offset",), "teeth", -30.0, 30.0, "scope_telemetry")
            if m_tooth["present"]:
                report.measurements_received.append(m_tooth)
                if m_tooth["status"] != "VALID":
                    report.data_quality_issues.append(m_tooth["reason"])

            report.module_dtc_relations.append(
                {
                    "root_module": "DME (7E0->7E8)",
                    "root_dtc": "P0016",
                    "cascade_modules": ["PSM+ (713->77D: C12080)", "PASM/PTM (755->7BF: C12097)"],
                    "mechanism": "DME pode invalidar flag de torque no barramento CAN ao registrar P0016, gerando C12080/C12097 em cascata.",
                }
            )

            if m_tooth["status"] == "VALID" and m_tooth["value"] != 0:
                report.evidences.append(
                    {
                        "code": "EVID-CAN-CASCADE-P0016",
                        "module": "DME / PSM+ / PASM",
                        "parameter": "DTC P0016 + C12080 + C12097 + tooth_offset",
                        "observed": f"P0016 + cascata CAN com defasagem medida de {m_tooth['value']} dente(s)",
                        "reference": "0 dentes de defasagem",
                        "source": m_tooth["source"],
                    }
                )
                report.hypotheses.append(
                    {
                        "id": "H1_CHASSIS_FAULT",
                        "status": "REJECTED",
                        "confidence": 0.05,
                        "confidence_basis": "Refutada por correlação P0016 + defasagem CKP/CMP medida.",
                        "statement": "Defeito primário nos módulos PSM+, PASM ou PTM.",
                    }
                )
                report.hypotheses.append(
                    {
                        "id": "H2_BANK1_VVT_TIMING",
                        "status": "CONFIRMED",
                        "confidence": 0.95,
                        "confidence_basis": "2/2 critérios: DTC P0016+cascata + defasagem CKP/CMP física != 0.",
                        "statement": "Falha mecânica/hidráulica de sincronismo de fase no Banco 1 gerando cascata CAN.",
                    }
                )
                report.technical_confirmations.append(
                    {"hypothesis_id": "H2_BANK1_VVT_TIMING", "criteria": ["DTC P0016+cascata", "tooth_offset != 0"]}
                )
                report.confirmations.append({"test_id": "TEST-P0016-SCOPE", "outcome": f"Defasagem medida: {m_tooth['value']} dente(s)."})
                report.conclusions.append(
                    {
                        "verdict": "Falha de sincronismo de fase no Banco 1 (P0016) confirmada por medição de defasagem CKP/CMP; C12080/C12097 são efeitos em cascata.",
                        "confidence": 0.95,
                        "evidence_refs": ["EVID-CAN-CASCADE-P0016"],
                    }
                )
            elif m_tooth["status"] == "VALID" and m_tooth["value"] == 0:
                report.hypotheses.append(
                    {
                        "id": "H2_BANK1_VVT_TIMING",
                        "status": "REJECTED",
                        "confidence": 0.1,
                        "confidence_basis": "Contradição: osciloscópio mediu tooth_offset = 0 dentes.",
                        "statement": "Defasagem mecânica permanente CKP/CMP descartada no teste atual (tooth_offset = 0).",
                    }
                )
                report.diagnostic_inferences.append(
                    {"inference": "P0016 presente com tooth_offset=0: investigar falha intermitente de atuador VVT, pressão de óleo ou sensor CMP."}
                )
            else:
                report.hypotheses.append(
                    {
                        "id": "H2_BANK1_VVT_TIMING",
                        "status": "POSSIBLE",
                        "confidence": None,
                        "confidence_basis": "INSUFFICIENT_DATA: apenas DTCs presentes; falta medição física CKP/CMP.",
                        "statement": "Possível falha de sincronismo no Banco 1 gerando cascata CAN (aguardando prova física CKP/CMP).",
                    }
                )
                report.discriminatory_tests.append(
                    {
                        "test_id": "TEST-P0016-FREEZE-FRAME-AND-SCOPE",
                        "title": "Auditoria do Freeze Frame Modo 02 + Sincronismo CKP vs CMP no Hantek 1008C",
                        "instrument": "vLinker MC+ (Modo 02) + Hantek 1008C (CH1 CKP, CH2 CMP)",
                        "procedure": "Verificar ECT/RPM no Freeze Frame e medir defasagem CKP/CMP no osciloscópio.",
                        "expected_result": "Defasagem != 0 confirma falha mecânica/hidráulica no Banco 1.",
                    }
                )

        # ── Rule B: Mercedes W910 SRS ORC177 B1C1E-13 -> U0452-FA ────────────
        if any(d.startswith("B1C1E") for d in norm_dtcs) or any(d.startswith("U0452") for d in norm_dtcs):
            m_squib = _extract_measurement(can, ("airbag_driver_squib_ohm",), "ohm", 0.1, 100.0, "can_telemetry")
            if not m_squib["present"] and "220100" in dids:
                m_squib = _extract_measurement(dids, ("220100",), "ohm", 0.1, 100.0, "uds_dids")

            m_mat = _extract_measurement(dids, ("220205",), "ohm", 0.1, 5000.0, "uds_dids")
            if not m_mat["present"] and "seat_occupancy_mat_status" in can:
                m_mat = {
                    "present": True,
                    "status": "VALID" if can["seat_occupancy_mat_status"] is not None else "MISSING",
                    "value": can["seat_occupancy_mat_status"],
                    "unit": "status",
                    "key": "seat_occupancy_mat_status",
                    "source": "can_telemetry",
                    "reason": "OK",
                }

            for m in (m_squib, m_mat):
                if m["present"]:
                    report.measurements_received.append(m)
                    if m["status"] != "VALID":
                        report.data_quality_issues.append(m["reason"])

            report.module_dtc_relations.append(
                {
                    "root_module": "SRS ORC177 (645->5C5)",
                    "root_dtc": "B1C1E-13",
                    "cascade_modules": ["CPC_NG (7E2->7EA: U0452-FA)"],
                    "mechanism": "Falha no circuito do tapete de ocupação (ORC177) pode propagar U0452-FA para o CPC_NG via EZS167.",
                }
            )

            squib_ok = m_squib["status"] == "VALID" and 1.8 <= float(m_squib["value"]) <= 3.5
            mat_open = m_mat["status"] == "VALID" and (
                str(m_mat["value"]).upper() in ("0XFF", "OPEN", "CIRCUITO_ABERTO")
                or (isinstance(m_mat["value"], (int, float)) and float(m_mat["value"]) > 1000.0)
            )

            if squib_ok and mat_open:
                report.evidences.append(
                    {
                        "code": "EVID-ORC177-MAT-VS-SQUIB",
                        "module": "SRS ORC177 (645->5C5)",
                        "parameter": "DID 22 01 00 (Squibs) vs DID 22 02 05 (Tapete Ocupação)",
                        "observed": f"Squibs={m_squib['value']} {m_squib['unit']} | Tapete={m_mat['value']}",
                        "reference": "Squibs: 2.2..3.3 Ω | Tapete W910: 300..400 Ω",
                        "source": f"{m_squib['source']} / {m_mat['source']}",
                    }
                )
                report.hypotheses.append(
                    {
                        "id": "H1_SQUIB_CLOCKSPRING",
                        "status": "REJECTED",
                        "confidence": 0.05,
                        "confidence_basis": "Squibs medidos dentro da faixa nominal (1.8-3.5 Ω).",
                        "statement": "Rompimento de espoleta pirotécnica (2.2-3.3 Ω).",
                    }
                )
                report.hypotheses.append(
                    {
                        "id": "H2_SEAT_OCCUPANCY_MAT_OPEN",
                        "status": "CONFIRMED",
                        "confidence": 0.95,
                        "confidence_basis": "2/2 medições válidas: squib OK e tapete em circuito aberto.",
                        "statement": "Circuito aberto na malha resistiva (300-400 Ω) do tapete sensor de ocupação do banco.",
                    }
                )
                report.technical_confirmations.append(
                    {"hypothesis_id": "H2_SEAT_OCCUPANCY_MAT_OPEN", "criteria": ["Squib nominal", "Tapete aberto medido"]}
                )
                report.conclusions.append(
                    {
                        "verdict": "Circuito aberto no tapete sensor de ocupação do banco (300-400 Ω) causando B1C1E-13 no ORC177 e U0452-FA em cascata no CPC_NG.",
                        "confidence": 0.95,
                        "evidence_refs": ["EVID-ORC177-MAT-VS-SQUIB"],
                    }
                )
            else:
                # Never fabricate 2.4 Ω or 0xFF!
                report.hypotheses.append(
                    {
                        "id": "H2_SEAT_OCCUPANCY_MAT_OPEN",
                        "status": "SUPPORTED" if (squib_ok or mat_open) else "POSSIBLE",
                        "confidence": None,
                        "confidence_basis": "INSUFFICIENT_DATA: faltam medições válidas simultâneas de Squib (22 01 00) e Tapete (22 02 05).",
                        "statement": "Suspeita de falha no tapete de ocupação do banco (ORC177); requer leitura real dos DIDs 22 01 00 / 22 02 05 e contraprova 330 Ω.",
                    }
                )
                report.discriminatory_tests.append(
                    {
                        "test_id": "TEST-330OHM-MAT-SIMULATION",
                        "title": "Leitura DIDs 22 01 00 / 22 02 05 + Contraprova Resistiva de 330 Ω",
                        "instrument": "Resistor de precisão 330 Ω + vLinker MC+ / DBScar VII (645->5C5)",
                        "procedure": "Ler DIDs 22 01 00 e 22 02 05; aplicar resistor de 330 Ω no conector do tapete e verificar transição de status 0x29 -> 0x28.",
                        "expected_result": "Squibs ~2.4 Ω e transição imediata para 0x28 confirmam falha no tapete.",
                    }
                )

        # ── Rule C: 8-Bit PID 010B 255 kPa Saturation Trap ───────────────────
        m_map = _extract_measurement(can, ("map_kpa", "010B"), "kPa", 0.0, 400.0, "can_telemetry")
        if m_map["present"]:
            report.measurements_received.append(m_map)
            if m_map["status"] != "VALID":
                report.data_quality_issues.append(m_map["reason"])
            elif m_map["value"] >= 255.0:
                report.evidences.append(
                    {
                        "code": "EVID-PID010B-255KPA-SATURATION",
                        "module": "ECM (7E0->7E8)",
                        "parameter": "PID 01 0B (MAP 8-bit)",
                        "observed": f"{m_map['value']} kPa (Saturado no teto de 1 byte = 255 kPa)",
                        "reference": "Acima de 255 kPa, o PID 010B corta o valor real.",
                        "source": m_map["source"],
                    }
                )
                report.hypotheses.append(
                    {
                        "id": "H_VNT_OVERBOOST_HIDDEN_BY_8BIT",
                        "status": "SUPPORTED",
                        "confidence": None,
                        "confidence_basis": "PID 010B saturou em 255 kPa; requer PID 0170 (16-bit) e DID 22 20 BD para confirmação.",
                        "statement": "Possível sobrealimentação > 255 kPa mascarada pelo limite de 1 byte do PID 010B.",
                    }
                )
                report.discriminatory_tests.append(
                    {
                        "test_id": "TEST-16BIT-BOOST-0170-AND-DID-2220BD",
                        "title": "Leitura Combinada 16-bit Boost (PID 01 70) + Posição G581 (DID 22 20 BD)",
                        "instrument": "vLinker MC+ / DBScar VII",
                        "procedure": "Monitorar PID 01 70 e DID 22 20 BD sob carga.",
                        "expected_result": "Revela pico real > 255 kPa e excursão em mV da cápsula G581.",
                    }
                )

        # ── Rule D: P0171 Static Ramp Differential Test ──────────────────────
        m_ltft = _extract_measurement(can, ("ltft_idle", "0107"), "%", -50.0, 50.0, "can_telemetry")
        m_stft = _extract_measurement(can, ("stft_idle", "0106"), "%", -50.0, 50.0, "can_telemetry")
        m_stft_hi = _extract_measurement(can, ("stft_3500rpm",), "%", -50.0, 50.0, "can_telemetry")

        for m in (m_ltft, m_stft, m_stft_hi):
            if m["present"]:
                report.measurements_received.append(m)
                if m["status"] != "VALID":
                    report.data_quality_issues.append(m["reason"])

        if "P0171" in dtc_bases or (m_ltft["status"] == "VALID" and m_ltft["value"] >= 20.0):
            if m_ltft["status"] == "VALID" and m_stft["status"] == "VALID":
                total_idle = round(m_ltft["value"] + m_stft["value"], 2)
                report.measurements_calculated.append(
                    {"name": "total_fuel_trim_idle", "value": total_idle, "unit": "%", "inputs": ["ltft_idle", "stft_idle"]}
                )
                report.evidences.append(
                    {
                        "code": "EVID-P0171-FUEL-TRIMS",
                        "module": "ECM",
                        "parameter": "STFT (0106) + LTFT (0107)",
                        "observed": f"Marcha Lenta: LTFT={m_ltft['value']}%, STFT={m_stft['value']}% (Total={total_idle}%)"
                        + (f" | 3500 RPM: STFT={m_stft_hi['value']}%" if m_stft_hi["status"] == "VALID" else ""),
                        "reference": "Soma STFT+LTFT entre -10% e +10%",
                        "source": m_ltft["source"],
                    }
                )

                if m_stft_hi["status"] == "VALID":
                    total_high = round(m_ltft["value"] + m_stft_hi["value"], 2)
                    report.measurements_calculated.append(
                        {"name": "total_fuel_trim_3500rpm", "value": total_high, "unit": "%", "inputs": ["ltft_idle", "stft_3500rpm"]}
                    )
                    if total_high >= total_idle or m_stft_hi["value"] > 3.0:
                        report.hypotheses.append(
                            {
                                "id": "H1_MANIFOLD_VACUUM_LEAK",
                                "status": "REJECTED",
                                "confidence": 0.05,
                                "confidence_basis": "Correção não caiu em alta rotação.",
                                "statement": "Pequena entrada falsa de ar (vácuo no coletor pós-borboleta).",
                            }
                        )
                        report.hypotheses.append(
                            {
                                "id": "H2_PROPORTIONAL_FLOW_DEFICIT_MAF_OR_FUEL",
                                "status": "CONFIRMED",
                                "confidence": 0.94,
                                "confidence_basis": "2/2 medições válidas (marcha lenta e 3500 RPM) confirmam déficit proporcional à vazão.",
                                "statement": f"Déficit proporcional à vazão (soma de +{total_idle}% na lenta para +{total_high}% a 3500 RPM): MAF subestimando ar ou baixa vazão de combustível.",
                            }
                        )
                        report.technical_confirmations.append(
                            {"hypothesis_id": "H2_PROPORTIONAL_FLOW_DEFICIT_MAF_OR_FUEL", "criteria": ["LTFT+STFT lenta", "LTFT+STFT 3500 RPM"]}
                        )
                        report.confirmations.append(
                            {"test_id": "TEST-STATIC-RAMP-P0171", "outcome": f"Soma STFT+LTFT subiu para +{total_high}% em alta rotação."}
                        )
                        report.conclusions.append(
                            {
                                "verdict": "Mistura pobre (P0171) por déficit proporcional à vazão (MAF ou pressão/vazão de combustível), descartado vazamento de vácuo de coletor.",
                                "confidence": 0.94,
                                "evidence_refs": ["EVID-P0171-FUEL-TRIMS"],
                            }
                        )
                    else:
                        report.hypotheses.append(
                            {
                                "id": "H1_MANIFOLD_VACUUM_LEAK",
                                "status": "CONFIRMED",
                                "confidence": 0.92,
                                "confidence_basis": "Correção caiu significativamente em alta rotação (diluição).",
                                "statement": f"Vazamento de vácuo no coletor de admissão (soma caiu de +{total_idle}% para +{total_high}% a 3500 RPM).",
                            }
                        )
                        report.technical_confirmations.append(
                            {"hypothesis_id": "H1_MANIFOLD_VACUUM_LEAK", "criteria": ["Queda de Fuel Trim em alta RPM"]}
                        )
                        report.conclusions.append(
                            {
                                "verdict": "Mistura pobre (P0171) causada por entrada falsa de ar (vazamento de vácuo no coletor).",
                                "confidence": 0.92,
                                "evidence_refs": ["EVID-P0171-FUEL-TRIMS"],
                            }
                        )
                else:
                    report.hypotheses.append(
                        {
                            "id": "H_P0171_PENDING_RAMP",
                            "status": "SUPPORTED",
                            "confidence": None,
                            "confidence_basis": "Fuel trim em lenta medido; falta medição em ~3400 RPM para discriminar vácuo vs MAF/combustível.",
                            "statement": "Mistura pobre em marcha lenta observada; necessário teste de rampa estática a 3400 RPM.",
                        }
                    )
                    report.discriminatory_tests.append(
                        {
                            "test_id": "TEST-STATIC-RAMP-P0171",
                            "title": "Teste de Rampa Estática (35s: 750 RPM vs 3400 RPM Constantes)",
                            "instrument": "vLinker MC+ (flight_recorder_3min.py --profile fuel_trim_ramp)",
                            "procedure": "Medir STFT (0106), LTFT (0107) e MAF (0110) por 15s em marcha lenta e 20s a ~3400 RPM.",
                            "expected_result": "Queda -> vazamento de vácuo; aumento/manutenção > +25% -> MAF ou bomba de combustível.",
                        }
                    )
            else:
                # P0171 present without valid LTFT/STFT measurements!
                report.hypotheses.append(
                    {
                        "id": "H_P0171_UNMEASURED",
                        "status": "POSSIBLE",
                        "confidence": None,
                        "confidence_basis": "INSUFFICIENT_DATA: DTC P0171 sem medições válidas de LTFT (0107) / STFT (0106).",
                        "statement": "DTC P0171 presente; medições de Fuel Trim ausentes ou inválidas.",
                    }
                )
                report.discriminatory_tests.append(
                    {
                        "test_id": "TEST-STATIC-RAMP-P0171",
                        "title": "Leitura de Fuel Trim (0106/0107) + Teste de Rampa Estática",
                        "instrument": "vLinker MC+ / DBScar VII",
                        "procedure": "Ler STFT (0106) e LTFT (0107) em marcha lenta e a ~3400 RPM.",
                        "expected_result": "Separa entrada falsa de ar de déficit de vazão.",
                    }
                )

        # ── Rule E: HPFP Low-Side MOSFET Failure (NEVER fabricate 11.5V!) ────
        m_rail = _extract_measurement(can, ("rail_pressure_bar", "0123"), "bar", 0.0, 2500.0, "can_telemetry")
        m_ch1 = _extract_measurement(scope, ("ch1_peak_v",), "V", -50.0, 100.0, "scope_telemetry")
        m_ch2 = _extract_measurement(scope, ("ch2_min_during_pulse_v",), "V", -50.0, 100.0, "scope_telemetry")
        m_dv = _extract_measurement(scope, ("hpfp_delta_v",), "V", -50.0, 100.0, "scope_telemetry")

        for m in (m_rail, m_ch1, m_ch2, m_dv):
            if m["present"]:
                report.measurements_received.append(m)
                if m["status"] != "VALID":
                    report.data_quality_issues.append(m["reason"])

        if any(d.startswith("P0251") for d in norm_dtcs) or (m_dv["status"] == "VALID" and m_dv["value"] == 0.0):
            report.module_dtc_relations.append(
                {
                    "root_module": "ECM Bosch MED17 (7E0->7E8)",
                    "root_dtc": "P0251-13",
                    "cascade_modules": ["ECM: P0087-62 (Rail Baixo)", "ECM: P053F-21 (Pressão Partida a Frio)"],
                    "mechanism": "Ausência de acionamento da válvula dosadora da HPFP mantém o Rail GDI na pressão da bomba de baixa.",
                }
            )

            # Compute delta_v ONLY if real CH1 and CH2 exist, or if explicit hpfp_delta_v exists
            delta_v: Optional[float] = None
            if m_ch1["status"] == "VALID" and m_ch2["status"] == "VALID":
                delta_v = round(m_ch1["value"] - m_ch2["value"], 2)
                report.measurements_calculated.append(
                    {"name": "hpfp_delta_v", "value": delta_v, "unit": "V", "inputs": ["ch1_peak_v", "ch2_min_during_pulse_v"]}
                )
            elif m_dv["status"] == "VALID":
                delta_v = m_dv["value"]

            if delta_v is not None and delta_v < 1.0 and (m_ch1["status"] == "VALID" or m_dv["status"] == "VALID"):
                rail_txt = f"{m_rail['value']} bar" if m_rail["status"] == "VALID" else "Não medido"
                ch1_txt = f"{m_ch1['value']}V" if m_ch1["status"] == "VALID" else "N/A"
                ch2_txt = f"{m_ch2['value']}V" if m_ch2["status"] == "VALID" else "N/A"
                report.evidences.append(
                    {
                        "code": "EVID-HPFP-RAIL-AND-SCOPE",
                        "module": "ECM Bosch MED17",
                        "parameter": "PID 0123 (Rail GDI) + Hantek 1008C CH1 (+V) vs CH2 (Retorno Low-Side PWM)",
                        "observed": f"Rail={rail_txt} | Hantek CH1={ch1_txt}, CH2={ch2_txt} (ΔV={delta_v}V)",
                        "reference": "Hantek CH2 deve aterrar a ~0V em PWM (ΔV ~ 11.5V)",
                        "source": m_ch1["source"] if m_ch1["status"] == "VALID" else m_dv["source"],
                    }
                )
                report.hypotheses.append(
                    {
                        "id": "H1_HPFP_VALVE_OR_HARNESS",
                        "status": "REJECTED",
                        "confidence": 0.05,
                        "confidence_basis": "Tensão presente nos dois lados sob carga sem chaveamento à massa.",
                        "statement": "Defeito mecânico na bomba HPFP ou chicote externo rompido.",
                    }
                )
                report.hypotheses.append(
                    {
                        "id": "H2_ECU_INTERNAL_MOSFET_OPEN",
                        "status": "CONFIRMED",
                        "confidence": 0.96,
                        "confidence_basis": "Medição física dual-channel sob carga comprovou ΔV < 1.0V.",
                        "statement": "Queima em circuito aberto do driver transistor MOSFET low-side PWM interno da ECM.",
                    }
                )
                report.technical_confirmations.append(
                    {"hypothesis_id": "H2_ECU_INTERNAL_MOSFET_OPEN", "criteria": ["Hantek CH1/CH2 ΔV < 1.0V"]}
                )
                report.confirmations.append(
                    {"test_id": "TEST-HANTEK-DUAL-CH-HPFP-LOAD", "outcome": f"ΔV medido = {delta_v}V sem aterramento no pino da ECM."}
                )
                report.conclusions.append(
                    {
                        "verdict": "Queima interna comprovada do driver negativo (MOSFET low-side PWM) da válvula dosadora da HPFP dentro da ECM.",
                        "confidence": 0.96,
                        "evidence_refs": ["EVID-HPFP-RAIL-AND-SCOPE"],
                    }
                )
            elif delta_v is not None and delta_v >= 5.0:
                report.hypotheses.append(
                    {
                        "id": "H2_ECU_INTERNAL_MOSFET_OPEN",
                        "status": "REJECTED",
                        "confidence": 0.05,
                        "confidence_basis": f"Driver chaveando normalmente (ΔV medido = {delta_v}V).",
                        "statement": "Queima do MOSFET low-side descartada; investigar válvula dosadora ou bomba HPFP mecânica.",
                    }
                )
            else:
                # NO scope measurement -> NEVER confirm ECU internal MOSFET failure!
                report.hypotheses.append(
                    {
                        "id": "H2_ECU_INTERNAL_MOSFET_OPEN",
                        "status": "POSSIBLE",
                        "confidence": None,
                        "confidence_basis": "INSUFFICIENT_DATA: DTC P0251/P0087 sem medição física do osciloscópio (CH1/CH2).",
                        "statement": "Possível falha no circuito da válvula dosadora HPFP (chicote, válvula ou driver MOSFET da ECM) — requer prova física no Hantek 1008C.",
                    }
                )
                report.discriminatory_tests.append(
                    {
                        "test_id": "TEST-HANTEK-DUAL-CH-HPFP-LOAD",
                        "title": "Prova Física Simultânea de 2 Canais sob Carga no Osciloscópio Hantek 1008C",
                        "instrument": "Hantek 1008C (CH1 +V, CH2 Retorno PWM ECM) + Lâmpada de Carga",
                        "procedure": "Conectar carga nos 2 pinos da válvula dosadora HPFP e capturar pulso inicial de partida.",
                        "expected_result": "ΔV = 0V (ambos em +V) confirma MOSFET aberto; ΔV ~11.5V descarta MOSFET.",
                    }
                )

        # ── Rule F: Mechanical Timing (tooth_offset) ─────────────────────────
        m_sync = _extract_measurement(scope, ("tooth_offset",), "teeth", -30.0, 30.0, "scope_telemetry")
        if m_sync["present"] and m_sync["status"] == "VALID" and m_sync["value"] != 0:
            direction = "atrasado" if m_sync["value"] > 0 else "adiantado"
            report.evidences.append(
                {
                    "code": "EVID-SCOPE-TOOTH-OFFSET",
                    "module": "Motor (CKP vs CMP)",
                    "parameter": "Defasagem de dentes da roda fônica (Hantek 1008C)",
                    "observed": f"{abs(m_sync['value'])} dente(s) {direction}",
                    "reference": "0 dentes de defasagem",
                    "source": m_sync["source"],
                }
            )
            if not any("EVID-SCOPE-TOOTH-OFFSET" in c.get("evidence_refs", []) or "EVID-CAN-CASCADE-P0016" in c.get("evidence_refs", []) for c in report.conclusions):
                report.conclusions.append(
                    {
                        "verdict": f"Sinal de fase {direction} em {abs(m_sync['value'])} dente(s) da roda fônica (sincronismo mecânico).",
                        "confidence": 0.96,
                        "evidence_refs": ["EVID-SCOPE-TOOTH-OFFSET"],
                    }
                )

        # ── 3. CORRELATE WITH REAL FIELD CASES & KNOWLEDGE CORE PLAYBOOKS ────
        from app.core.knowledge_core import knowledge_core

        combined_params = {**{str(k): v for k, v in can.items()}, **{str(k): v for k, v in dids.items()}}
        report.matched_field_cases = knowledge_engine.correlate_telemetry(
            dtcs=norm_dtcs,
            pids_dids=combined_params,
            symptoms=sym_list,
            vehicle_hint=vehicle_profile,
        )[:3]

        if norm_dtcs:
            cascades = knowledge_core.correlate_cascade(norm_dtcs).get("cascades", [])
            for cas in cascades:
                if not any(r.get("root_dtc") == cas["source_id"] for r in report.module_dtc_relations):
                    report.module_dtc_relations.append(
                        {
                            "root_dtc": cas["source_id"],
                            "cascade_dtc": cas["target_id"],
                            "mechanism": cas["mechanism"],
                            "source": cas["source"],
                        }
                    )
            if not report.discriminatory_tests:
                for dcode in norm_dtcs:
                    for pb in knowledge_core.query_playbooks(dtc=dcode).get("playbooks", []):
                        report.discriminatory_tests.append(
                            {
                                "test_id": pb["playbook_id"],
                                "title": pb["title"],
                                "instrument": ", ".join(json.loads(pb["tools_json"] or "[]")),
                                "procedure": " -> ".join(json.loads(pb["sequence_json"] or "[]")),
                                "expected_result": " | ".join(json.loads(pb["expected_responses_json"] or "[]")),
                            }
                        )

        # Set overall diagnostic_state
        if report.conclusions:
            report.diagnostic_state = "CONFIRMED"
        elif any(h.get("status") == "SUPPORTED" for h in report.hypotheses):
            report.diagnostic_state = "SUPPORTED"
        elif report.data_quality_issues and not report.evidences:
            report.diagnostic_state = "INSUFFICIENT_DATA"
        elif report.hypotheses:
            report.diagnostic_state = "INSUFFICIENT_DATA" if any("INSUFFICIENT_DATA" in (h.get("confidence_basis") or "") for h in report.hypotheses) else "POSSIBLE"
        elif norm_dtcs or sym_list:
            report.diagnostic_state = "INSUFFICIENT_DATA"
        else:
            report.diagnostic_state = "UNASSESSED"

        # ── 4. PERSIST TO EVIDENCE LEDGER IF REQUESTED (BATCH) ───────────────
        if persist_to_ledger and session_id:
            batch_items: List[Dict[str, Any]] = []
            for obs in report.observations:
                batch_items.append({"artifact_type": "OBSERVATION", "title": obs.get("type", "OBSERVATION"), "summary": obs.get("description", "")})
            for ev in report.evidences:
                batch_items.append({
                    "artifact_type": "EVIDENCE",
                    "title": ev.get("code", "EVIDENCE"),
                    "summary": f"{ev.get('parameter')}: {ev.get('observed')}",
                    "module_id": ev.get("module", ""),
                    "decoded_value": str(ev.get("observed", "")),
                    "reference_range": str(ev.get("reference", "")),
                })
            for hyp in report.hypotheses:
                batch_items.append({
                    "artifact_type": "HYPOTHESIS",
                    "title": hyp.get("id", "HYPOTHESIS"),
                    "summary": hyp.get("statement", ""),
                    "confidence": float(hyp.get("confidence") or 0.0),
                    "status": hyp.get("status", "POSSIBLE"),
                })
            for tst in report.discriminatory_tests:
                batch_items.append({
                    "artifact_type": "DISCRIMINATORY_TEST",
                    "title": tst.get("title", "DISCRIMINATORY_TEST"),
                    "summary": tst.get("procedure", ""),
                    "reference_range": tst.get("expected_result", ""),
                    "metadata": {"instrument": tst.get("instrument", "")},
                })
            for cnf in report.confirmations:
                batch_items.append({"artifact_type": "CONFIRMATION", "title": cnf.get("test_id", "CONFIRMATION"), "summary": cnf.get("outcome", "")})
            for cnc in report.conclusions:
                batch_items.append({
                    "artifact_type": "CONCLUSION",
                    "title": "VEREDITO_PERICIAL",
                    "summary": cnc.get("verdict", ""),
                    "confidence": float(cnc.get("confidence") or 0.0),
                })
            if batch_items:
                await evidence_engine.record_artifacts_batch(session_id, batch_items)

        return report.to_dict()


epistemic_diagnostic_engine = EpistemicDiagnosticEngine()
