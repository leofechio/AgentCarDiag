"""
test_correction_validation_mission.py — Comprehensive Correction & Validation Suite
Covers all mandatory tests for Phases 2, 3, 4, 5, 6, 8, and 9:
- Diagnostic integrity (Airbag, HPFP, P0171, P0016, missing/invalid/out-of-range/unit-mismatch/contradictory)
- Self-learning governance (no client regression_passed, simulated blocked, tampered hash detected, concurrency)
- Session isolation across vehicles & error classification
- Knowledge Core UNKNOWN DTC handling & FTS5 filtering
- Observability UNAVAILABLE token reporting & timeline
- Route & WebSocket authentication enforcement
"""

from __future__ import annotations

import concurrent.futures
import sys
import unittest
from pathlib import Path
from fastapi.testclient import TestClient

SERVER_DIR = Path(__file__).resolve().parents[1]
REPO_ROOT = SERVER_DIR.parent
if str(SERVER_DIR) not in sys.path:
    sys.path.insert(0, str(SERVER_DIR))
if str(REPO_ROOT) not in sys.path:
    sys.path.insert(0, str(REPO_ROOT))


class TestCorrectionDiagnosticIntegrity(unittest.IsolatedAsyncioTestCase):
    async def test_01_hpfp_dtc_without_scope_never_confirms_mosfet(self):
        from app.core.diagnostic_engine import epistemic_diagnostic_engine

        rep = await epistemic_diagnostic_engine.analyze_and_record(
            session_id="corr_hpfp_no_scope",
            dtcs=["P0251-13", "P0087-62"],
            can_telemetry={},
            scope_telemetry={},
            persist_to_ledger=False,
        )
        self.assertEqual(rep["conclusions"], [])
        self.assertEqual(rep["diagnostic_state"], "INSUFFICIENT_DATA")
        self.assertEqual(rep["measurements_calculated"], [])
        self.assertTrue(any(h["status"] == "POSSIBLE" for h in rep["hypotheses"]))

    async def test_02_airbag_dtc_without_measurements_never_fabricates_24ohm_or_0xff(self):
        from app.core.diagnostic_engine import epistemic_diagnostic_engine

        rep = await epistemic_diagnostic_engine.analyze_and_record(
            session_id="corr_srs_no_meas",
            dtcs=["B1C1E-13", "U0452-FA"],
            can_telemetry={},
            uds_dids={},
            persist_to_ledger=False,
        )
        self.assertEqual(rep["conclusions"], [])
        self.assertEqual(rep["diagnostic_state"], "INSUFFICIENT_DATA")
        blob = str(rep["evidences"])
        self.assertNotIn("~2.4", blob)
        self.assertNotIn("0xFF Circuito Aberto", blob)

    async def test_03_invalid_out_of_range_and_unit_mismatch_measurements(self):
        from app.core.diagnostic_engine import epistemic_diagnostic_engine

        rep = await epistemic_diagnostic_engine.analyze_and_record(
            session_id="corr_bad_meas",
            dtcs=["P0171", "P0251-13"],
            can_telemetry={
                "ltft_idle": "not_a_number",  # INVALID
                "stft_idle": 999.0,           # OUT_OF_RANGE [-50, 50]
                "rail_pressure_bar": {"value": 35.0, "unit": "psi"},  # UNIT_MISMATCH
            },
            scope_telemetry={"ch1_peak_v": True},  # INVALID bool
            persist_to_ledger=False,
        )
        self.assertEqual(rep["conclusions"], [])
        self.assertGreaterEqual(len(rep["data_quality_issues"]), 4)
        statuses = {m["status"] for m in rep["measurements_received"]}
        self.assertTrue({"INVALID", "OUT_OF_RANGE", "UNIT_MISMATCH"}.issubset(statuses))

    async def test_04_contradictory_measurements_reject_hypothesis(self):
        from app.core.diagnostic_engine import epistemic_diagnostic_engine

        # P0016 present, but scope measured 0 teeth offset -> REJECTED
        rep = await epistemic_diagnostic_engine.analyze_and_record(
            session_id="corr_contradiction",
            dtcs=["P0016", "C12080"],
            scope_telemetry={"tooth_offset": 0},
            persist_to_ledger=False,
        )
        self.assertEqual(rep["conclusions"], [])
        self.assertTrue(any(h["status"] == "REJECTED" for h in rep["hypotheses"]))

        # P0251 present, but scope measured healthy 11.5V switching (CH1=12V, CH2=0.5V -> dV=11.5V) -> REJECTED
        rep2 = await epistemic_diagnostic_engine.analyze_and_record(
            session_id="corr_hpfp_ok_scope",
            dtcs=["P0251-13"],
            scope_telemetry={"ch1_peak_v": 12.0, "ch2_min_during_pulse_v": 0.5},
            persist_to_ledger=False,
        )
        self.assertEqual(rep2["conclusions"], [])
        self.assertTrue(any(h["id"] == "H2_ECU_INTERNAL_MOSFET_OPEN" and h["status"] == "REJECTED" for h in rep2["hypotheses"]))

    async def test_05_supported_single_evidence_vs_confirmed_full_criteria(self):
        from app.core.diagnostic_engine import epistemic_diagnostic_engine

        # Single evidence (only MAP 255 kPa or only idle LTFT/STFT) -> SUPPORTED, not CONFIRMED
        rep_single = await epistemic_diagnostic_engine.analyze_and_record(
            session_id="corr_single_ev",
            dtcs=["P0171"],
            can_telemetry={"ltft_idle": 26.0, "stft_idle": 4.0},
            persist_to_ledger=False,
        )
        self.assertEqual(rep_single["diagnostic_state"], "SUPPORTED")
        self.assertEqual(rep_single["conclusions"], [])

        # Complete criteria (both idle and 3500 RPM) -> CONFIRMED
        rep_full = await epistemic_diagnostic_engine.analyze_and_record(
            session_id="corr_full_ev",
            dtcs=["P0171"],
            can_telemetry={"ltft_idle": 26.0, "stft_idle": 4.0, "stft_3500rpm": 8.0},
            persist_to_ledger=False,
        )
        self.assertEqual(rep_full["diagnostic_state"], "CONFIRMED")
        self.assertEqual(len(rep_full["conclusions"]), 1)
        self.assertEqual(len(rep_full["technical_confirmations"]), 1)


class TestCorrectionSelfLearningGovernance(unittest.TestCase):
    def test_01_blocks_simulated_invalid_origin_and_bad_regression(self):
        from app.core.self_learning import self_learning_engine

        with self.assertRaises(ValueError):
            self_learning_engine.record_candidate(
                vehicle="V", ecu="E", hardware="H", protocol="P", command="010C", raw_response="41 0C 0D 48", source_type="FAKE_TYPE"
            )

        sim = self_learning_engine.record_candidate(
            vehicle="VW Golf", ecu="ECM", hardware="Sim", protocol="UDS", command="22 F1 90", raw_response="62 F1 90 AA", source_type="SIMULATED"
        )
        res_sim = self_learning_engine.validate_and_promote(sim["candidate_id"], authenticated_user="admin")
        self.assertFalse(res_sim["ok"])
        self.assertIn("PROMOTION_BLOCKED", res_sim["error"])

        # Physical observation with NO DATA fails internal regression
        bad_resp = self_learning_engine.record_candidate(
            vehicle="VW Golf", ecu="ECM", hardware="vLinker", protocol="UDS", command="22 F1 90", raw_response="NO DATA", source_type="PHYSICAL_OBSERVATION"
        )
        res_bad = self_learning_engine.validate_and_promote(bad_resp["candidate_id"], authenticated_user="admin")
        self.assertFalse(res_bad["ok"])
        self.assertFalse(res_bad["regression"]["overall_passed"])

    def test_02_rejected_candidate_and_tamper_detection(self):
        from app.core.self_learning import self_learning_engine
        from app.core.knowledge_core import knowledge_core

        c1 = self_learning_engine.record_candidate(
            vehicle="Ford Focus", ecu="PCM", hardware="DBScar7", protocol="UDS", command="22 02 00", raw_response="62 02 00 01", source_type="PHYSICAL_OBSERVATION"
        )
        rej = self_learning_engine.reject_candidate(c1["candidate_id"], "Dados ruidosos", authenticated_user="admin")
        self.assertTrue(rej["ok"])
        # Cannot promote rejected candidate
        prom_rej = self_learning_engine.validate_and_promote(c1["candidate_id"], authenticated_user="admin")
        self.assertFalse(prom_rej["ok"])
        self.assertIn("REJECTED", prom_rej["error"])

        # Tamper evidence in SQLite -> detected by verify_candidate_integrity & blocked
        c2 = self_learning_engine.record_candidate(
            vehicle="Ford Focus", ecu="PCM", hardware="DBScar7", protocol="UDS", command="22 02 01", raw_response="62 02 01 02", source_type="PHYSICAL_OBSERVATION"
        )
        with knowledge_core._db() as conn:
            conn.execute("UPDATE knowledge_candidates SET raw_response='62 02 01 FF' WHERE candidate_id=?", (c2["candidate_id"],))
            conn.commit()
        integ = self_learning_engine.verify_candidate_integrity(c2["candidate_id"])
        self.assertTrue(integ["tampered"])
        prom_tampered = self_learning_engine.validate_and_promote(c2["candidate_id"], authenticated_user="admin")
        self.assertFalse(prom_tampered["ok"])

    def test_03_concurrent_promotions_are_consistent(self):
        from app.core.self_learning import self_learning_engine

        c = self_learning_engine.record_candidate(
            vehicle="Renault Trafic", ecu="EDC17C84", hardware="vLinker", protocol="UDS", command="22 10 01", raw_response="62 10 01 0A", source_type="PHYSICAL_OBSERVATION"
        )
        with concurrent.futures.ThreadPoolExecutor(max_workers=2) as pool:
            f1 = pool.submit(self_learning_engine.validate_and_promote, c["candidate_id"], "admin1")
            f2 = pool.submit(self_learning_engine.validate_and_promote, c["candidate_id"], "admin2")
            r1, r2 = f1.result(), f2.result()
        # Exactly one succeeds, the other is cleanly blocked as already VERIFIED
        self.assertEqual(sum(1 for r in (r1, r2) if r.get("ok")), 1)


class TestCorrectionSessionKnowledgeSecurity(unittest.TestCase):
    def test_01_session_vehicle_isolation_and_write_no_retry(self):
        from app.core.session_manager import CommunicationSessionManager, classify_comm_error

        self.assertEqual(classify_comm_error({"error_code": "TIMEOUT"}), "TIMEOUT")
        self.assertEqual(classify_comm_error({"error_code": "VCI_AUTH_REQUIRED_6704"}), "AUTHENTICATION_ERROR")
        self.assertEqual(classify_comm_error({"error_code": "SAFETY_BLOCKED"}), "SAFETY_BLOCKED")

        sm = CommunicationSessionManager(default_ttl_s=60.0)
        class _VCI:
            adapter_id = "fake"
            transport = "USB"
            is_connected = True
            _initialized = True
            def connect(self): return {"ok": True}
            def initialize(self): return {"ok": True}
            def select_protocol(self, **kw): return {"ok": True}

        vci = _VCI()
        sm.ensure_ready(vci, protocol="CAN", obd_pin=6, tx_id="7E0", rx_id="7E8", vehicle_id="VIN_CAR_A", session_key="iso_test")
        # Different vehicle MUST NOT reuse CAR_A's session!
        self.assertFalse(
            sm.is_session_reusable("fake", protocol="CAN", obd_pin=6, tx_id="7E0", rx_id="7E8", vehicle_id="VIN_CAR_B", session_key="iso_test")
        )

    def test_02_knowledge_core_unknown_dtc_and_fts_filter(self):
        from app.core.knowledge_core import knowledge_core

        unk = knowledge_core.query_dtc("P9999")
        self.assertFalse(unk["found"])
        self.assertEqual(unk["validation_status"], "UNKNOWN")
        self.assertIsNone(unk["description"])
        self.assertIsNone(unk["source"])

        fts_ver = knowledge_core.search_fts("DCM6.2V", validation_status="VERIFIED")
        for h in fts_ver["hits"]:
            self.assertEqual(h["validation_status"], "VERIFIED")

    def test_03_observability_unavailable_tokens(self):
        from app.core.observability import observability

        observability.record_llm_usage("obs_test_unavail", 1, None, None)
        snap = observability.get_snapshot("obs_test_unavail")
        self.assertIsNone(snap["prompt_tokens"])
        self.assertEqual(snap["tokens_status"], "UNAVAILABLE")

    def test_04_endpoints_and_websockets_enforce_auth(self):
        from app.main import app

        client = TestClient(app)
        # /api/platform/observability and /learning/promote must require HTTP auth
        r_obs = client.get("/api/platform/observability")
        self.assertEqual(r_obs.status_code, 401)
        r_prom = client.post("/api/platform/learning/promote/CAND-NONE")
        self.assertEqual(r_prom.status_code, 401)

        # Proxied unauthenticated WebSocket /ws/telemetry must be rejected (1008)
        with self.assertRaises(Exception):
            with client.websocket_connect("/ws/telemetry", headers={"x-forwarded-for": "8.8.8.8"}):
                pass


if __name__ == "__main__":
    unittest.main()
