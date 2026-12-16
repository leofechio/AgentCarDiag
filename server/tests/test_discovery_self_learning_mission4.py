"""
test_discovery_self_learning_mission4.py — Integrated Tests for Discovery, Web Research,
Experiment Planner, Intelligent Fallback, Self-Learning, Observability & Regression.
(Uses explicit mocks/simulations for network & hardware; never claims physical vehicle validation.)
"""

from __future__ import annotations

import json
import sys
import unittest
from pathlib import Path

SERVER_DIR = Path(__file__).resolve().parents[1]
REPO_ROOT = SERVER_DIR.parent
if str(SERVER_DIR) not in sys.path:
    sys.path.insert(0, str(SERVER_DIR))
if str(REPO_ROOT) not in sys.path:
    sys.path.insert(0, str(REPO_ROOT))


class TestMission4DiscoveryAndSelfLearning(unittest.IsolatedAsyncioTestCase):
    def test_01_unknown_operation_gap_detection_and_experiment_planner(self):
        from app.core.discovery_engine import discovery_engine

        gap = discovery_engine.identify_knowledge_gap(
            vehicle_text="Lancia Thesis 2004",
            dtc="P1999",
            ecu_name="ECU_DESCONHECIDA_XYZ",
            session_id="m4_sess_1",
        )
        self.assertTrue(gap["has_gaps"])
        self.assertIn("dtc_definition:P1999", gap["missing"])
        self.assertIn("ecu_profile:ECU_DESCONHECIDA_XYZ", gap["missing"])

        # Read-only experiment plan vs write-containing plan
        ro_plan = discovery_engine.planner.create_plan(
            objective="Ler identificação UDS da ECU desconhecida",
            hypothesis="ECU responde ao serviço 22 F1 90 / 22 F1 87",
            proposed_commands=["22 F1 90", "22 F1 87"],
            session_id="m4_sess_1",
        )
        self.assertFalse(ro_plan.requires_authorization)
        self.assertEqual(ro_plan.risk_level, "LOW_READ_ONLY")

        rw_plan = discovery_engine.planner.create_plan(
            objective="Teste ativo",
            hypothesis="Atuador responde a 2F",
            proposed_commands=["2F 01 02 03"],
            session_id="m4_sess_1",
        )
        self.assertTrue(rw_plan.requires_authorization)
        self.assertEqual(rw_plan.risk_level, "HIGH_AUTH_REQUIRED")

    def test_02_intelligent_fallback_power_vci_and_protocol(self):
        from app.core.discovery_engine import discovery_engine

        # Low battery must NOT declare protocol incompatible
        low_bat = discovery_engine.fallback.analyze_failure(
            failed_vci="vlinker_ble",
            failed_protocol="ISO_15765_4_CAN_11B_500K",
            battery_voltage=10.8,
        )
        self.assertEqual(low_bat["cause_category"], "LOW_BATTERY_VOLTAGE")
        self.assertFalse(low_bat["protocol_declared_incompatible"])

        # Alternative VCI when vLinker hits non-Pin-7 K-Line
        vci_fb = discovery_engine.fallback.analyze_failure(
            failed_vci="vlinker_ble",
            failed_protocol="ISO_14230_4_KWP_FAST",
            obd_pin=8,
            battery_voltage=12.6,
        )
        self.assertEqual(vci_fb["cause_category"], "HARDWARE_PIN_LIMITATION")
        self.assertEqual(vci_fb["next_vci"], "dbscar7_usb")

        # Alternative protocol without repeating identical attempt
        proto_fb = discovery_engine.fallback.analyze_failure(
            failed_vci="dbscar7_usb",
            failed_protocol="ISO_15765_4_CAN_11B_500K",
            obd_pin=6,
            battery_voltage=12.6,
            attempted_paths=["dbscar7_usb:ISO_15765_4_CAN_11B_500K:pin6"],
        )
        self.assertNotEqual(
            f"{proto_fb['next_vci']}:{proto_fb['next_protocol']}:pin{proto_fb['next_pin']}",
            "dbscar7_usb:ISO_15765_4_CAN_11B_500K:pin6",
        )

    def test_03_scoped_web_research_stored_as_documented(self):
        from app.core.discovery_engine import WebResearchClient

        fake_ddg = json.dumps({
            "Heading": "Bosch EDC16C39 Pinout & UDS",
            "AbstractText": "Pin 7 K-Line / CAN 6-14 diagnostic addressing for EDC16C39.",
            "AbstractURL": "https://example.org/edc16c39-doc",
            "AbstractSource": "ExampleOEMDoc",
            "RelatedTopics": [],
        })
        client = WebResearchClient(fetcher=lambda _url: fake_ddg)
        res = client.search_and_store(
            topic="pinout DID",
            brand="Fiat",
            model="Ducato",
            year=2008,
            ecu="EDC16C39",
            session_id="m4_sess_1",
        )
        self.assertTrue(res["ok"])
        self.assertEqual(res["count"], 1)
        self.assertEqual(res["records"][0]["validation_status"], "DOCUMENTED")
        self.assertIn("Fiat Ducato 2008", res["records"][0]["vehicle_scope"])

    def test_04_self_learning_cycle_blocks_unvalidated_and_versions_promotion(self):
        from app.core.self_learning import self_learning_engine

        # External reference candidate must NEVER be promoted to VERIFIED
        web_cand = self_learning_engine.record_candidate(
            vehicle="VW Golf 2016",
            ecu="DCM6.2V",
            hardware="vLinker MC+",
            protocol="UDS_ISO_14229",
            command="22 99 99",
            raw_response="62 99 99 01",
            source="https://example.org/forum",
            source_type="EXTERNAL_REFERENCE",
            session_id="m4_sess_1",
        )
        self.assertEqual(web_cand["validation_status"], "EXPERIMENTAL")
        blocked_web = self_learning_engine.validate_and_promote(
            web_cand["candidate_id"], authenticated_user="lead_engineer", session_id="m4_sess_1"
        )
        self.assertFalse(blocked_web["ok"])
        self.assertIn("PROMOTION_BLOCKED", blocked_web["error"])

        # Physical observation candidate: blocked without auth, promoted when authenticated & internal regression passes
        veh_cand = self_learning_engine.record_candidate(
            vehicle="VW Multivan T6 2016",
            ecu="DCM6.2V",
            sw_version="6207",
            hardware="vLinker MC+",
            protocol="UDS_ISO_14229",
            command="22 20 BD",
            raw_response="62 20 BD 03 0C",
            decoded_value="780 mV",
            source="field_session:CASE-001",
            source_type="PHYSICAL_OBSERVATION",
            session_id="m4_sess_1",
        )
        comp = self_learning_engine.compare_candidate(veh_cand["candidate_id"])
        self.assertTrue(comp["ok"])

        blocked_auth = self_learning_engine.validate_and_promote(
            veh_cand["candidate_id"], authenticated_user="", session_id="m4_sess_1"
        )
        self.assertFalse(blocked_auth["ok"])

        promoted = self_learning_engine.validate_and_promote(
            veh_cand["candidate_id"],
            authenticated_user="lead_engineer",
            correction_reason="Validated against CASE-001 telemetry",
            session_id="m4_sess_1",
        )
        self.assertTrue(promoted["ok"])
        self.assertEqual(promoted["validation_status"], "VERIFIED")
        self.assertTrue(promoted["regression"]["overall_passed"])

        hist = self_learning_engine.get_history(entity_id=promoted["param_id"])
        self.assertGreaterEqual(len(hist), 1)

    async def test_05_observability_and_unified_tools_integration(self):
        from app.core.observability import observability
        from app.core.unified_tools import tool_registry

        # Invoke Mission 4 tools via unified registry
        gap_res = await tool_registry.invoke("discover_gaps", {"vehicle_text": "BMW E46 2002", "dtc": "P0171"})
        self.assertIn("vehicle_plan", gap_res)

        fb_res = await tool_registry.invoke(
            "fallback_analyze",
            {"failed_vci": "vlinker_ble", "failed_protocol": "ISO_14230_4_KWP_FAST", "obd_pin": 8, "battery_voltage": 12.5},
        )
        self.assertEqual(fb_res["next_vci"], "dbscar7_usb")

        snap = observability.get_snapshot("m4_sess_1")
        self.assertIn("elapsed_ms", snap)
        self.assertGreaterEqual(len(snap["knowledge_consulted"]), 1)
        self.assertGreaterEqual(len(snap["unknowns_identified"]), 1)
        self.assertGreaterEqual(len(snap["hypotheses_tested"]), 1)
        self.assertGreaterEqual(len(snap["knowledge_updates"]), 1)


if __name__ == "__main__":
    unittest.main()
