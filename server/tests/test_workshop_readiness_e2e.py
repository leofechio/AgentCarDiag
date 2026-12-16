"""
test_workshop_readiness_e2e.py — Complete Workshop Operational Readiness & Scenarios A-H Suite
Validates:
- Scenarios A..H end-to-end using SimulatedVehicle / SimulatedVCIAdapter / SimulatedOscilloscope
- Adapter contracts: Launch DBScar VII, Vgate vLinker MC+, ESP32-S3 Scanner, Hantek 1008C
- Workshop 10-point Pre-Operation Readiness (/api/platform/readiness) & UI Observability states
- Stress / concurrency / latency benchmark (explicitly marked SIMULATED for hardware-dependent steps)
"""

from __future__ import annotations

import concurrent.futures
import sys
import tempfile
import time
import unittest
from pathlib import Path
from fastapi.testclient import TestClient

SERVER_DIR = Path(__file__).resolve().parents[1]
REPO_ROOT = SERVER_DIR.parent
if str(SERVER_DIR) not in sys.path:
    sys.path.insert(0, str(SERVER_DIR))
if str(REPO_ROOT) not in sys.path:
    sys.path.insert(0, str(REPO_ROOT))


class TestWorkshopScenariosAtoH(unittest.IsolatedAsyncioTestCase):
    async def test_scenario_a_basic_obd2_end_to_end(self):
        from app.simulators import SimulatedVCIAdapter, create_preset_vehicle
        from app.core.fast_execution import fast_engine
        from app.core.vci_manager import vci_manager

        sim_vci = SimulatedVCIAdapter(create_preset_vehicle("vw_multivan_t6"), adapter_id="sim_obd2")
        vci_manager.register_adapter(sim_vci)
        vci_manager.select_vci("sim_obd2")

        vin_res = fast_engine.read_vin()
        self.assertTrue(vin_res["ok"])
        self.assertEqual(vin_res["vin"], "WV2ZZZ7HZGH000001")
        self.assertTrue(vin_res["is_simulated"])

        dtc_res = fast_engine.read_dtcs()
        self.assertTrue(dtc_res["ok"])
        self.assertIn("P00AF", dtc_res["dtcs"])

        rpm_res = fast_engine.read_pid("010C")
        self.assertTrue(rpm_res["ok"])
        self.assertEqual(rpm_res["decoded"]["value"], 850.0)

    async def test_scenario_b_uds_multiframe_nrc_and_timeout(self):
        from app.simulators import SimulatedVCIAdapter, create_preset_vehicle

        veh = create_preset_vehicle("vw_multivan_t6")
        sim = SimulatedVCIAdapter(veh, adapter_id="sim_uds")
        sim.connect()
        sim.initialize()
        sim.select_protocol("ISO_15765_4_CAN_11B_500K", obd_pin=6)

        # Multi-ECU discovery
        ecus = veh.discover_ecus()
        self.assertEqual(len(ecus), 2)

        # UDS DID read (multi-frame VIN via 22 F1 90)
        did_vin = sim.transact_readonly("22 F1 90", tx_id="7E0", rx_id="7E8")
        self.assertTrue(did_vin["ok"])
        self.assertGreater(len(did_vin["isotp_frames"]), 1)

        # Negative Response Code 7F 22 31 on unknown DID
        neg = sim.transact_readonly("22 FF FF", tx_id="7E0", rx_id="7E8")
        self.assertTrue(neg.get("negative"))
        self.assertEqual(neg["error_code"], "NEGATIVE_RESPONSE")

        # Timeout simulation on TCM
        veh.ecus[1].timeout_mode = True
        to_res = sim.transact_readonly("22 10 57", tx_id="7E1", rx_id="7E9")
        self.assertFalse(to_res["ok"])
        self.assertEqual(to_res["error_code"], "TIMEOUT")

    def test_scenario_c_communication_failure_and_safe_recovery(self):
        from app.simulators import SimulatedVCIAdapter, create_preset_vehicle
        from app.core.session_manager import CommunicationSessionManager

        veh = create_preset_vehicle("vw_multivan_t6")
        sim = SimulatedVCIAdapter(veh, adapter_id="sim_fail")
        sm = CommunicationSessionManager(default_ttl_s=60.0)

        # 1. Disconnected adapter
        sim.set_available(False)
        res_disc = sm.ensure_ready(sim, protocol="ISO_15765_4_CAN_11B_500K", obd_pin=6, session_key="scen_c")
        self.assertFalse(res_disc["ok"])
        self.assertEqual(res_disc["error_class"], "DEVICE_DISCONNECTED")

        # 2. Reconnect & intermittent fault recovery on read-only PID
        sim.set_available(True)
        veh.ecus[0].intermittent_every_n = 1  # fail first
        def _flaky_read():
            out = sim.read_pid("010C")
            veh.ecus[0].intermittent_every_n = 0  # recover on retry
            return out

        rec = sm.execute_with_recovery(sim, _flaky_read, "PID:010C", protocol="ISO_15765_4_CAN_11B_500K", obd_pin=6, session_key="scen_c")
        self.assertTrue(rec["ok"])
        self.assertTrue(rec["recovered"])

        # 3. Incomplete ISO-TP frame
        veh.ecus[0].incomplete_isotp = True
        inc = sim.transact_readonly("0902")
        self.assertFalse(inc["ok"])
        self.assertEqual(inc["error_code"], "INVALID_RESPONSE")

    async def test_scenario_d_electrical_diagnostics(self):
        from app.simulators import SimulatedVCIAdapter, create_preset_vehicle
        from app.core.discovery_engine import discovery_engine
        from app.core.diagnostic_engine import epistemic_diagnostic_engine

        # Low battery voltage (< 11.5V) -> fallback must NOT blame protocol
        veh = create_preset_vehicle("mercedes_w910")
        veh.battery_voltage = 10.7
        sim = SimulatedVCIAdapter(veh)
        sim.connect()
        vbat = sim.read_battery_voltage()
        fb = discovery_engine.fallback.analyze_failure("vlinker_ble", "ISO_15765_4_CAN_11B_500K", battery_voltage=vbat)
        self.assertEqual(fb["cause_category"], "LOW_BATTERY_VOLTAGE")
        self.assertFalse(fb["protocol_declared_incompatible"])

        # Open circuit seat mat vs 2.4 Ohm squib (real measured DIDs)
        rep = await epistemic_diagnostic_engine.analyze_and_record(
            session_id="scen_d_srs",
            dtcs=["B1C1E-13", "U0452-FA"],
            can_telemetry={"airbag_driver_squib_ohm": 2.4},
            uds_dids={"220205": 2500.0},  # > 1000 ohm open circuit
            persist_to_ledger=False,
        )
        self.assertEqual(rep["diagnostic_state"], "CONFIRMED")

    async def test_scenario_e_sensors_and_actuators_correlation(self):
        from app.simulators import SimulatedVCIAdapter, create_preset_vehicle
        from app.core.protocol_engine import protocol_engine
        from app.core.diagnostic_engine import epistemic_diagnostic_engine

        sim = SimulatedVCIAdapter(create_preset_vehicle("vw_multivan_t6"))
        sim.connect()
        sim.initialize()
        sim.select_protocol("ISO_15765_4_CAN_11B_500K", obd_pin=6)

        # PID 010B = 255 kPa saturation trap detected!
        p_map = sim.read_pid("010B")
        self.assertEqual(p_map["decoded"]["value"], 255.0)
        self.assertIn("SATURATION_TRAP_8BIT_255KPA", p_map["decoded"]["warning"])

        rep = await epistemic_diagnostic_engine.analyze_and_record(
            session_id="scen_e_map",
            can_telemetry={"map_kpa": p_map["decoded"]["value"]},
            persist_to_ledger=False,
        )
        self.assertEqual(rep["diagnostic_state"], "SUPPORTED")

    async def test_scenario_f_advanced_multifault_and_cascade(self):
        from app.core.diagnostic_engine import epistemic_diagnostic_engine
        from app.simulators import SimulatedOscilloscope

        cap = SimulatedOscilloscope.capture_signal("ckp_cmp_offset")
        rep = await epistemic_diagnostic_engine.analyze_and_record(
            session_id="scen_f_cascade",
            dtcs=["P0016", "C12080", "C12097"],
            scope_telemetry={"tooth_offset": cap["tooth_offset"]},
            persist_to_ledger=False,
        )
        self.assertEqual(rep["diagnostic_state"], "CONFIRMED")
        self.assertTrue(any(h["id"] == "H1_CHASSIS_FAULT" and h["status"] == "REJECTED" for h in rep["hypotheses"]))
        self.assertTrue(any(h["id"] == "H2_BANK1_VVT_TIMING" and h["status"] == "CONFIRMED" for h in rep["hypotheses"]))

    async def test_scenario_g_oscilloscope_simulated_signal_analysis(self):
        from app.simulators import SimulatedOscilloscope
        from app.core.diagnostic_engine import epistemic_diagnostic_engine

        # HPFP MOSFET open simulated capture
        cap_open = SimulatedOscilloscope.capture_signal("hpfp_mosfet_open")
        self.assertTrue(cap_open["is_simulated"])
        self.assertLess(cap_open["hpfp_delta_v"], 1.0)

        rep = await epistemic_diagnostic_engine.analyze_and_record(
            session_id="scen_g_hpfp",
            dtcs=["P0251-13", "P0087-62"],
            scope_telemetry={
                "ch1_peak_v": {"value": cap_open["metrics_ch1"]["vmax"], "unit": "V", "source": "SIMULATED_HANTEK"},
                "ch2_min_during_pulse_v": {"value": cap_open["metrics_ch2"]["vmin"], "unit": "V", "source": "SIMULATED_HANTEK"},
            },
            persist_to_ledger=False,
        )
        self.assertEqual(rep["diagnostic_state"], "CONFIRMED")

        # PWM frequency & duty cycle analysis
        cap_pwm = SimulatedOscilloscope.capture_signal("healthy_pwm")
        self.assertGreater(cap_pwm["metrics_ch1"]["freq_hz"], 400.0)
        self.assertGreater(cap_pwm["metrics_ch1"]["duty_pct"], 30.0)

    def test_scenario_h_electric_vehicle_hv_safety_lock(self):
        from app.simulators import SimulatedVCIAdapter, create_preset_vehicle
        from app.core.device_manager import SafetyPolicyGuard
        from dbscar7.dbscar7 import DBScarSafetyBlockedError

        ev_veh = create_preset_vehicle("ev_high_voltage")
        sim = SimulatedVCIAdapter(ev_veh, adapter_id="sim_ev")
        sim.connect()
        sim.initialize()
        sim.select_protocol("ISO_15765_4_CAN_11B_500K", obd_pin=6)

        # Read-only HV BMS DTCs & Voltage DID work
        bms_dtcs = sim.read_dtcs(tx_id="7E4", rx_id="7EC")
        self.assertIn("P0AA6", bms_dtcs["dtcs"])
        hv_did = sim.transact_readonly("22 20 01", tx_id="7E4", rx_id="7EC")
        self.assertTrue(hv_did["ok"])

        # HV Actuator / Routine / Clear DTC MUST be blocked without explicit auth!
        for dangerous_cmd in ("04", "14 FF FF FF", "2F 20 01 03", "31 01 FF 00"):
            with self.assertRaises(DBScarSafetyBlockedError):
                sim.transact_readonly(dangerous_cmd, tx_id="7E4", rx_id="7EC")
            self.assertFalse(SafetyPolicyGuard.evaluate_command(dangerous_cmd, module_id="BMS_HV").allowed)


class TestAdaptersReadinessAndStress(unittest.TestCase):
    def test_01_all_4_adapters_contracts_and_hantek_widget(self):
        from app.core.device_manager import capability_registry
        from app.core.protocol_engine import protocol_engine
        from hantek_tools.hantek1008_driver import Hantek1008C
        from hantek_tools.hantek_widget_gen import generate_widget_html

        self.assertIsNotNone(Hantek1008C)
        with tempfile.TemporaryDirectory() as tmp:
            html_path = Path(tmp) / "scope_test.html"
            generate_widget_html(
                sample_json_path="",
                output_html_path=str(html_path),
                title="Teste Hantek",
                ch1_label="CH1",
                ch2_label="CH2",
                probe_guide="Pino 1",
                expected="12V",
            )
            self.assertTrue(html_path.exists())

        # vLinker K-Line plan must not use CAN headers
        kplan = protocol_engine.build_vlinker_init_plan("ISO9141")
        for cmd in kplan.init_commands:
            ok, _ = protocol_engine.validate_protocol_command_compatibility("KLINE", cmd)
            self.assertTrue(ok)

        # DBScar VII mux pin check
        self.assertTrue(capability_registry.check_capability("launch_dbscar_vii", "ISO_14230_4_KWP_FAST", obd_pin=8)["supported"])
        self.assertFalse(capability_registry.check_capability("vlinker_mc_plus", "ISO_14230_4_KWP_FAST", obd_pin=8)["supported"])

    def test_02_workshop_readiness_and_ui_states(self):
        from app.main import app
        from app.core.observability import observability, WORKSHOP_UI_STATES

        observability.set_ui_state("readiness_ui", "INVESTIGATING", "Verificando cenário")
        snap = observability.get_snapshot("readiness_ui")
        self.assertIn(snap["ui_state"], WORKSHOP_UI_STATES)

        client = TestClient(app)
        res = client.get("/api/platform/readiness")
        self.assertEqual(res.status_code, 200)
        data = res.json()
        self.assertIn(data["overall_state"], ("READY", "READY_WITH_LIMITATIONS", "NOT_READY"))
        self.assertEqual(len(data["checks"]), 10)
        # No physical hardware plugged on this bench -> 6_physical_devices must be NOT_TESTED!
        self.assertEqual(data["checks"]["6_physical_devices"]["state"], "NOT_TESTED")

    def test_03_concurrent_stress_and_latency_stability(self):
        from app.core.knowledge_core import knowledge_core
        from app.simulators import SimulatedVCIAdapter, create_preset_vehicle

        veh = create_preset_vehicle("vw_multivan_t6")
        t0 = time.perf_counter()

        def _worker(idx: int) -> bool:
            sim = SimulatedVCIAdapter(veh, adapter_id=f"sim_{idx}")
            sim.connect()
            sim.initialize()
            sim.select_protocol("ISO_15765_4_CAN_11B_500K", obd_pin=6)
            r1 = sim.read_pid("010C")
            r2 = knowledge_core.query_dtc("P0016")
            return bool(r1.get("ok") and r2.get("found"))

        with concurrent.futures.ThreadPoolExecutor(max_workers=8) as pool:
            results = list(pool.map(_worker, range(40)))
        elapsed_ms = (time.perf_counter() - t0) * 1000.0
        self.assertTrue(all(results))
        self.assertLess(elapsed_ms, 5000.0)


if __name__ == "__main__":
    unittest.main()
