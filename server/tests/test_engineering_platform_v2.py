"""
test_engineering_platform_v2.py — Comprehensive Verification Suite for AgentCarDiag Evolution (Etapas 2 a 9)
"""

import json
import pytest
from starlette.testclient import TestClient

from app.main import app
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
    HallucinationGuard,
)


@pytest.fixture(scope="module")
def client():
    return TestClient(app, client=("127.0.0.1", 50000))


# ─── ETAPA 2 & 3: ARCHITECTURE, RELIABILITY & EVENT BUS ───────────────────────

@pytest.mark.asyncio
async def test_event_bus_integrity_and_subscriber_isolation():
    received = []

    async def good_subscriber(ev):
        received.append(ev)

    async def failing_subscriber(ev):
        raise RuntimeError("Simulated subscriber failure")

    event_bus.subscribe("test.reliability.*", good_subscriber)
    event_bus.subscribe("test.reliability.*", failing_subscriber)

    ev = await event_bus.publish(
        topic="test.reliability.check",
        payload={"metric": "RPM", "value": 2336},
        source="unit_test",
        session_id="sess_rel_01",
        persist_critical=True,
    )

    assert ev.seq_id > 0
    assert len(ev.integrity_hash) == 16
    assert len(received) == 1
    assert received[0].event_id == ev.event_id
    # Failing subscriber must not prevent delivery to good subscriber and must spool to disk
    assert event_bus.spooled_count >= 1


def test_platform_health_endpoint(client):
    res = client.get("/api/platform/health")
    assert res.status_code == 200
    data = res.json()
    assert data["status"] in ("HEALTHY", "DEGRADED")
    assert "storage" in data
    assert "can_buffer" in data["storage"]
    assert "event_bus" in data
    assert "devices" in data
    assert len(data["devices"]) >= 4


# ─── ETAPA 4: AUTOMOTIVE INTELLIGENCE & EPISTEMIC ENGINE ──────────────────────

def test_epistemic_can_cascade_panamera_p0016(client):
    res = client.post(
        "/api/platform/epistemic/analyze",
        json={
            "session_id": "test_ep_panamera",
            "vehicle_profile": "Porsche Panamera 970 V8",
            "symptoms": ["MIL ON", "Falha PSM", "Perturbação Tração Total PTM na partida a frio"],
            "dtcs": ["P0016", "C12080", "C12097"],
            "can_telemetry": {"ect_c": 20, "rpm": 1343},
        },
    )
    assert res.status_code == 200
    data = res.json()
    ep = data["epistemic_report"]

    assert len(ep["observations"]) >= 2
    assert len(ep["evidences"]) >= 1
    assert len(ep["hypotheses"]) >= 2
    assert len(ep["discriminatory_tests"]) >= 1
    assert len(ep["conclusions"]) >= 1
    assert len(ep["module_dtc_relations"]) >= 1

    rel = ep["module_dtc_relations"][0]
    assert rel["root_dtc"] == "P0016"
    assert any("C12080" in m for m in rel["cascade_modules"])

    # Verify hash-chained epistemic ledger persistence
    ledger_res = client.get("/api/platform/epistemic/ledger/test_ep_panamera")
    assert ledger_res.status_code == 200
    ledger = ledger_res.json()
    assert ledger["chain_integrity_verified"] is True
    assert ledger["total_artifacts"] >= 6


def test_epistemic_static_ramp_p0171_differential(client):
    # Case where STFT rises at 3500 RPM (+8.59% on top of +25.0% LTFT = +33.59%), refuting vacuum leak
    res = client.post(
        "/api/platform/epistemic/analyze",
        json={
            "session_id": "test_ep_p0171_ramp",
            "vehicle_profile": "Audi A4 B6",
            "dtcs": ["P0171"],
            "can_telemetry": {
                "ltft_idle": 25.0,
                "stft_idle": -0.8,
                "stft_3500rpm": 8.59,
            },
        },
    )
    assert res.status_code == 200
    ep = res.json()["epistemic_report"]
    statuses = {h["id"]: h["status"] for h in ep["hypotheses"]}
    assert statuses.get("H1_MANIFOLD_VACUUM_LEAK") == "REFUTED"
    assert statuses.get("H2_PROPORTIONAL_FLOW_DEFICIT_MAF_OR_FUEL") == "CONFIRMED"
    assert len(ep["confirmations"]) >= 1


def test_epistemic_hpfp_mosfet_hantek_proof(client):
    res = client.post(
        "/api/platform/epistemic/analyze",
        json={
            "session_id": "test_ep_courier_mosfet",
            "vehicle_profile": "Ford Transit Courier 1.0 EcoBoost",
            "dtcs": ["P0251-13", "P0087-62", "P053F-21"],
            "can_telemetry": {"rail_pressure_bar": 7.25},
            "scope_telemetry": {
                "hpfp_delta_v": 0.0,
                "ch1_peak_v": 11.5,
                "ch2_min_during_pulse_v": 11.5,
            },
        },
    )
    assert res.status_code == 200
    data = res.json()
    assert "MOSFET" in data["recommendation"]["veredicto_principal"]
    assert data["recommendation"]["certeza_pct"] >= 95


# ─── ETAPA 5: KNOWLEDGE ENGINE & 10 REAL FIELD CASES (ANONYMIZED) ─────────────

def test_knowledge_base_ten_cases_and_anonymization(client):
    import re

    res = client.get("/api/platform/knowledge/cases")
    assert res.status_code == 200
    data = res.json()
    assert data["total_matched"] == 10

    for idx, case in enumerate(data["cases"], start=1):
        veh = case.get("vehicle", {})
        plate_masked = veh.get("plate_masked", "")
        vin_masked = veh.get("vin_masked", "")
        assert re.fullmatch(r"CASE-\d{2}-ES", plate_masked), f"Unmasked plate in case {idx}: {plate_masked}"
        assert vin_masked.endswith("******") and len(vin_masked) == 17, f"Unmasked VIN in case {idx}: {vin_masked}"

    raw_json = json.dumps(data["cases"], ensure_ascii=False)
    # Verify no unmasked 17-character ISO 3779 VIN or real Spanish license plate (0000 XXX, excluding RPM) exists in the dataset
    assert re.search(r"\b[A-HJ-NPR-Z0-9]{17}\b", raw_json) is None
    assert re.search(r"\b\d{4}\s+(?!RPM\b)[B-DF-HJ-NP-TV-Z]{3}\b", raw_json) is None


def test_knowledge_base_multi_criteria_search_and_graph(client):
    # Search by DTC B1C1E-13
    r_dtc = client.get("/api/platform/knowledge/cases", params={"dtc": "B1C1E-13"})
    assert r_dtc.status_code == 200
    assert r_dtc.json()["total_matched"] == 1
    assert r_dtc.json()["cases"][0]["case_id"] == "CASE-002"

    # Search by module DCM6.2V
    r_mod = client.get("/api/platform/knowledge/cases", params={"module": "DCM6.2V"})
    assert r_mod.status_code == 200
    assert r_mod.json()["total_matched"] == 1
    assert r_mod.json()["cases"][0]["case_id"] == "CASE-001"

    # Search by protocol KWP2000_ON_CAN
    r_proto = client.get("/api/platform/knowledge/cases", params={"protocol": "KWP2000_ON_CAN"})
    assert r_proto.status_code == 200
    assert r_proto.json()["total_matched"] == 1
    assert r_proto.json()["cases"][0]["case_id"] == "CASE-007"

    # Search by procedure 330 Ohms
    r_proc = client.get("/api/platform/knowledge/cases", params={"procedure": "330 Ohms"})
    assert r_proc.status_code == 200
    assert r_proc.json()["total_matched"] == 1

    # Relational Graph
    r_graph = client.get("/api/platform/knowledge/graph")
    assert r_graph.status_code == 200
    g = r_graph.json()
    assert g["total_cases"] == 10
    assert g["nodes_count"] > 30
    assert any(e["relation"] == "CAUSES_CASCADE_DTC" for e in g["edges"])


# ─── ETAPA 6: HARDWARE CAPABILITIES, PROTOCOL ENGINE & SAFETY GUARD ───────────

def test_hardware_capability_pin_isolation(client):
    # vLinker MC+ supports K-Line on Pin 7
    r_pin7 = client.post(
        "/api/platform/devices/verify-capability",
        json={"device_family": "vlinker_mc_plus", "protocol": "ISO_9141_2_5BAUD", "obd_pin": 7},
    )
    assert r_pin7.status_code == 200
    assert r_pin7.json()["supported"] is True

    # vLinker MC+ does NOT natively support K-Line on Pin 8 (BMW body) without multiplexer/adapter
    r_pin8 = client.post(
        "/api/platform/devices/verify-capability",
        json={"device_family": "vlinker_mc_plus", "protocol": "DS2_KLINE_PIN8_MUX", "obd_pin": 8},
    )
    assert r_pin8.status_code == 200
    assert r_pin8.json()["supported"] is False
    assert r_pin8.json()["recommended_device"] == "launch_dbscar_vii"

    # Launch DBScar VII natively supports K-Line on Pin 8 via internal matrix (Opcode 60 1E)
    r_dbscar = client.post(
        "/api/platform/devices/verify-capability",
        json={"device_family": "launch_dbscar_vii", "protocol": "DS2_KLINE_PIN8_MUX", "obd_pin": 8},
    )
    assert r_dbscar.status_code == 200
    assert r_dbscar.json()["supported"] is True


def test_protocol_engine_plans_and_8bit_255kpa_trap(client):
    # CAN plan includes anti-BUFFER FULL flow control
    r_plan = client.post(
        "/api/platform/protocols/plan",
        json={"mode": "CAN_11B", "tx_id": "645", "rx_id": "5C5"},
    )
    assert r_plan.status_code == 200
    cmds = r_plan.json()["init_commands"]
    assert "ATSH 645" in cmds
    assert "ATCRA 5C5" in cmds
    assert "ATFCSD 300000" in cmds

    # Golden rules block ATCM 000 and block CAN 11-bit headers on K-Line
    ok_cm, _ = protocol_engine.validate_protocol_command_compatibility("CAN_11B", "ATCM 000")
    assert ok_cm is False
    ok_kl, _ = protocol_engine.validate_protocol_command_compatibility("KLINE", "ATSH 7E0")
    assert ok_kl is False

    # PID 010B 255 kPa saturation trap detection
    r_pid = client.post(
        "/api/platform/protocols/decode-pid",
        json={"pid": "010B", "data_bytes": [255]},
    )
    assert r_pid.status_code == 200
    decoded = r_pid.json()
    assert decoded["value"] == 255.0
    assert "SATURATION_TRAP_8BIT_255KPA" in (decoded["warning"] or "")

    # Renault X84 service interval hex decoder (Case #7: 21 11 = 1E 0C, 21 12 = 37 B8 00 97)
    srv = protocol_engine.decode_renault_service_interval("1E 0C", "37 B8 00 97")
    assert srv["configured_ceiling_km"] == 30000
    assert srv["configured_ceiling_months"] == 12
    assert srv["remaining_km"] == 14264
    assert srv["remaining_days"] == 151
    assert srv["service_overdue"] is False


def test_safety_policy_guard_blocks_unauthorized_writes(client):
    # Read-only commands allowed
    r_read = client.post(
        "/api/platform/safety/validate-command",
        json={"command": "22 04 07"},
    )
    assert r_read.json()["allowed"] is True

    # VAG KWP read DTCs (18 00 FF 00) allowed
    r_vag_read = client.post(
        "/api/platform/safety/validate-command",
        json={"command": "18 00 FF 00"},
    )
    assert r_vag_read.json()["allowed"] is True

    # Clear DTC (14 FF FF FF), Write DID (2E F1 90), Flash Download (34), Actuator Control (2F) blocked without auth
    for unsafe_cmd in ("04", "14 FF FF FF", "18 04 00", "2E F1 90", "2F 10 01 03", "34 00 44"):
        r_unsafe = client.post(
            "/api/platform/safety/validate-command",
            json={"command": unsafe_cmd},
        )
        assert r_unsafe.json()["allowed"] is False
        assert "BLOCKED_BY_SAFETY_POLICY" in r_unsafe.json()["reason"]


# ─── ETAPA 7: ADAPTIVE FLIGHT RECORDER, RECOVERY, REPLAY & TEMPORAL SYNC ──────

def test_adaptive_flight_recorder_markers_recovery_and_sync(client):
    sess_id = "test_flight_multivan_t6"

    # Sample 1: Normal idle (500 ms interval)
    r1 = client.post(
        "/api/platform/flight/ingest",
        json={
            "session_id": sess_id,
            "values": {"010C": 800.0, "010D": 0.0, "010B": 91.0, "0133": 91.0, "0149": 14.5},
            "raw_hex_map": {"010C": "41 0C 0C 80"},
        },
    )
    assert r1.status_code == 200
    assert r1.json()["adaptive_control"]["polling_mode"] == "NORMAL_ADAPTIVE"
    assert r1.json()["adaptive_control"]["recommended_interval_ms"] == 500

    # Sample 2: Transient anomaly — Pedal crosses 61.6% with 0.00 bar boost at 2336 RPM -> switches to FAST_TRANSIENT (100 ms)
    r2 = client.post(
        "/api/platform/flight/ingest",
        json={
            "session_id": sess_id,
            "values": {"010C": 2336.0, "010D": 58.0, "010B": 90.0, "0133": 90.0, "0149": 62.0},
            "raw_hex_map": {"0149": "41 49 9E"},
        },
    )
    assert r2.status_code == 200
    d2 = r2.json()
    assert d2["adaptive_control"]["polling_mode"] == "FAST_TRANSIENT"
    assert d2["adaptive_control"]["recommended_interval_ms"] == 100
    assert "TORQUE_CUT_THRESHOLD_ZONE" in d2["sample"]["active_markers"]
    assert "UNDERBOOST_UNDER_LOAD" in d2["sample"]["active_markers"]
    assert d2["sample"]["derived"]["boost_rel_bar"] == 0.0

    # Add manual operator marker
    r_mk = client.post(
        "/api/platform/flight/marker",
        json={
            "session_id": sess_id,
            "code": "OPERATOR_FELT_JERK",
            "description": "Corte brusco sentido ao cruzar 61.6% de pedal em 2ª marcha",
        },
    )
    assert r_mk.status_code == 200

    # Recover session from disk .jsonl & verify replay
    r_rec = client.post(f"/api/platform/flight/recover/{sess_id}")
    assert r_rec.status_code == 200
    assert r_rec.json()["recovered"] is True
    assert r_rec.json()["samples_recovered"] >= 2

    r_rep = client.get(f"/api/platform/flight/replay/{sess_id}")
    assert r_rep.status_code == 200
    rep_data = r_rep.json()
    assert rep_data["returned_samples_count"] >= 2
    assert len(rep_data["markers"]) >= 2

    # Multi-device temporal synchronization between OBD sample and Hantek 1008C burst
    obd_mono = d2["sample"]["mono_ms"]
    r_sync = client.post(
        "/api/platform/flight/sync",
        json={
            "obd_samples": [d2["sample"]],
            "scope_captures": [
                {
                    "device": "Hantek_1008C",
                    "mono_ms": obd_mono + 35.0,
                    "metrics_ch1": {"vmin": 0.0, "vmax": 11.5, "vpp": 11.5},
                    "metrics_ch2": {"vmin": 0.0, "vmax": 11.5, "vpp": 11.5},
                }
            ],
        },
    )
    assert r_sync.status_code == 200
    sync_data = r_sync.json()
    assert sync_data["correlations_count"] == 1
    assert sync_data["correlations"][0]["sync_quality"] == "HIGH_PRECISION"


# ─── ETAPA 8: HYBRID AI ORCHESTRATOR & ANTI-HALLUCINATION GUARDRAILS ──────────

def test_hallucination_guard_blocks_fabricated_hex_pinouts_and_unsafe_commands():
    raw_ai_output = {
        "veredicto_principal": "O módulo respondeu o frame hexadecimal inventado 7F 22 99 88 77 66 55 44 no Pino 8 via K-Line direta.",
        "certeza_pct": 85,
        "passos_oficina": [
            "Conectar vLinker MC+ diretamente no Pino 8 para ler K-Line.",
            "Resposta recebida: DE AD BE EF CA FE BA BE.",
        ],
        "proposed_commands": ["22 04 07", "14 FF FF FF", "2E F1 90 01"],
    }

    sanitized, violations = HallucinationGuard.validate_and_sanitize_recommendation(
        raw_ai_output,
        live_evidence={"raw": "62 04 07 00 0E"},
        device_family="vlinker_mc_plus",
    )

    assert sanitized["guardrail_verified"] is False
    assert len(violations) >= 4
    assert "[HEX_NAO_VERIFICADO_REMOVIDO]" in sanitized["veredicto_principal"]
    # Only read-only command 22 04 07 remains; 14 FF FF FF and 2E F1 90 01 are stripped!
    assert sanitized["proposed_commands"] == ["22 04 07"]


# ─── ETAPA 9: OPERATIONAL DASHBOARD INTERFACE ─────────────────────────────────

def test_dashboard_includes_engineering_platform_console(client):
    res_js = client.get("/static/platform.js")
    assert res_js.status_code == 200
    assert "runEpistemicWorkbenchAnalysis" in res_js.text
    assert "verifyHardwarePinCapabilityUI" in res_js.text
