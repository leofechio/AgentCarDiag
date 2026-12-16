"""
test_fast_execution_mission2.py — Comprehensive Mission 2 Test Suite
Validates:
- Auto VCI selection & Hardware Capability Registry (validated vs theoretical)
- Protocol & OBD-II pin selection
- Communication Session Manager reuse & smart recovery
- Deterministic Fast Execution Engine (zero-LLM)
- Decoding (PIDs, 255 kPa trap, DTCs, VIN, Renault 21 11/21 12)
- In-memory catalog caching & Knowledge Core lookups
- Unified Agent Tools discovery, invocation & Dev Agent safety
- Contextualized SafetyPolicyGuard (AT/ST + UDS/KWP/OBD)
- Driver & route regression (dbscar7, FastAPI diagnosis fast path)
"""

from __future__ import annotations

import os
import sys
import unittest
from pathlib import Path
from unittest.mock import patch

SERVER_DIR = Path(__file__).resolve().parents[1]
REPO_ROOT = SERVER_DIR.parent
if str(SERVER_DIR) not in sys.path:
    sys.path.insert(0, str(SERVER_DIR))
if str(REPO_ROOT) not in sys.path:
    sys.path.insert(0, str(REPO_ROOT))


class _FakeVCIAdapter:
    """In-memory mock VCI adapter for testing session reuse & recovery without claiming physical hardware."""

    def __init__(self, adapter_id: str = "fake_vci", fail_first_tx: bool = False) -> None:
        self.adapter_id = adapter_id
        self.family = "launch_dbscar_vii"
        self.transport = "USB_CDC_SERIAL"
        self._connected = False
        self._initialized = False
        self.connect_calls = 0
        self.init_calls = 0
        self.proto_calls = 0
        self.fail_first_tx = fail_first_tx
        self.tx_calls = 0

    @property
    def is_connected(self) -> bool:
        return self._connected

    def detect(self):
        return {"adapter_id": self.adapter_id, "available": True}

    def connect(self):
        self.connect_calls += 1
        self._connected = True
        return {"ok": True}

    def disconnect(self):
        self._connected = False
        self._initialized = False
        return {"ok": True}

    def reconnect(self):
        self.disconnect()
        return self.connect()

    def initialize(self):
        self.init_calls += 1
        self._initialized = True
        return {"ok": True}

    def select_protocol(self, protocol: str, obd_pin: int = 7, baudrate=None):
        self.proto_calls += 1
        return {"ok": True, "protocol": protocol, "obd_pin": obd_pin}

    def read_pid(self, pid_hex: str, tx_id: str = "7E0", rx_id: str = "7E8"):
        self.tx_calls += 1
        if self.fail_first_tx and self.tx_calls == 1:
            return {"ok": False, "error_code": "TIMEOUT", "error": "Simulated transient timeout"}
        return {"ok": True, "decoded": {"pid": pid_hex, "value": 850.0, "unit": "RPM"}}

    def get_connection_info(self):
        return {"adapter_id": self.adapter_id, "connected": self._connected}


class TestMission2FastExecution(unittest.IsolatedAsyncioTestCase):
    def test_01_hardware_capability_registry_validated_vs_theoretical(self):
        from app.core.device_manager import capability_registry

        profiles = capability_registry.list_profiles()
        for key in ("vlinker_mc_plus", "launch_dbscar_vii", "hantek_1008c", "esp32s3_scanner", "esp32s3_oscilloscope"):
            self.assertIn(key, profiles)
            p = profiles[key]
            self.assertIn("validation_status", p)
            self.assertIn("validated_capabilities", p)
            self.assertIn("theoretical_capabilities", p)
            self.assertIn("limitations", p)
            self.assertIn("buses", p)

        # vLinker cannot mux K-Line Pin 8; DBScar VII can
        v_check = capability_registry.check_capability("vlinker_mc_plus", "ISO_14230_4_KWP_FAST", obd_pin=8)
        self.assertFalse(v_check["supported"])
        d_check = capability_registry.check_capability("launch_dbscar_vii", "ISO_14230_4_KWP_FAST", obd_pin=8)
        self.assertTrue(d_check["supported"])

    def test_02_contextualized_safety_policy_guard(self):
        from app.core.device_manager import SafetyPolicyGuard

        # Must NOT blindly allow AT/ST commands
        dec_atcm = SafetyPolicyGuard.evaluate_command("ATCM 000", protocol="CAN_11B")
        self.assertFalse(dec_atcm.allowed)
        self.assertEqual(dec_atcm.potential_effect, "CAN_BUFFER_FULL_SATURATION")

        dec_atpp = SafetyPolicyGuard.evaluate_command("ATPP 0C ON", protocol="CAN_11B")
        self.assertFalse(dec_atpp.allowed)

        dec_atz_flash = SafetyPolicyGuard.evaluate_command("ATZ", context="ACTIVE_FLASHING")
        self.assertFalse(dec_atz_flash.allowed)

        dec_atz_idle = SafetyPolicyGuard.evaluate_command("ATZ", context="DIAGNOSTIC_READ")
        self.assertTrue(dec_atz_idle.allowed)

        # Programming session 10 02 blocked; diagnostic 10 03 allowed
        self.assertFalse(SafetyPolicyGuard.evaluate_command("10 02", protocol="UDS").allowed)
        self.assertTrue(SafetyPolicyGuard.evaluate_command("10 03", protocol="UDS").allowed)

        # Destructive / state-changing SIDs blocked without auth, allowed with auth+scope
        for cmd in ("04", "14 FF FF FF", "2E F1 90", "2F 01 02 03", "31 01 05 01", "34 00 44"):
            self.assertFalse(SafetyPolicyGuard.evaluate_command(cmd).allowed, f"{cmd} should be blocked")

        ok_auth, _ = SafetyPolicyGuard.validate_command_safety(
            "04", explicit_authorization_token="OP-TOKEN-1", authorized_scope={"OBD_CLEAR_DTC"}
        )
        self.assertTrue(ok_auth)

        # Read-only commands allowed
        for cmd in ("010C", "03", "0902", "22 F1 90", "19 02 FF", "18 00 FF 00"):
            self.assertTrue(SafetyPolicyGuard.evaluate_command(cmd).allowed, f"{cmd} should be allowed")

    def test_03_session_manager_reuse_and_smart_recovery(self):
        import uuid
        from app.core.session_manager import CommunicationSessionManager

        skey = f"test_sess_{uuid.uuid4().hex[:8]}"
        sm = CommunicationSessionManager(default_ttl_s=60.0)
        adapter = _FakeVCIAdapter(fail_first_tx=True)

        # First call performs handshake once
        r1 = sm.ensure_ready(adapter, protocol="ISO_15765_4_CAN_11B_500K", obd_pin=6, tx_id="7E0", rx_id="7E8", session_key=skey)
        self.assertTrue(r1["ok"])
        self.assertFalse(r1["reused"])
        self.assertEqual(adapter.init_calls, 1)

        # Second call reuses valid session (0 extra handshakes)
        r2 = sm.ensure_ready(adapter, protocol="ISO_15765_4_CAN_11B_500K", obd_pin=6, tx_id="7E0", rx_id="7E8", session_key=skey)
        self.assertTrue(r2["ok"])
        self.assertTrue(r2["reused"])
        self.assertEqual(adapter.init_calls, 1)
        self.assertEqual(sm.get_state(skey).reused_count, 1)

        # Execute with recovery: first tx fails -> recovers -> succeeds on retry
        res = sm.execute_with_recovery(
            adapter=adapter,
            fn=lambda: adapter.read_pid("010C"),
            command_label="PID:010C",
            protocol="ISO_15765_4_CAN_11B_500K",
            obd_pin=6,
            tx_id="7E0",
            rx_id="7E8",
            session_key=skey,
        )
        self.assertTrue(res["ok"])
        self.assertTrue(res.get("recovered"))
        self.assertEqual(adapter.tx_calls, 2)
        self.assertEqual(sm.get_state(skey).recovery_count, 1)

    def test_04_fast_execution_and_decoding(self):
        from app.core.fast_execution import fast_engine
        from app.core.protocol_engine import protocol_engine

        # Zero-LLM vehicle & protocol resolution
        veh = fast_engine.identify_vehicle(vehicle_text="BMW E46 2002")
        self.assertTrue(veh["fast_path"])
        self.assertEqual(veh["llm_calls"], 0)
        self.assertEqual(veh["vehicle_plan"]["brand_key"], "bmw_mini")
        self.assertEqual(veh["adapter_recommendation"]["primary_adapter"], "DBSCAR7")

        # PID decoding + 255 kPa saturation trap
        rpm = fast_engine.decode_response("pid", "41 0C 0D 48", pid="010C")
        self.assertEqual(rpm["decoded"]["value"], 850.0)
        self.assertEqual(rpm["decoded"]["unit"], "RPM")

        map_trap = protocol_engine.decode_obd_pid("010B", [255])
        self.assertEqual(map_trap["value"], 255.0)
        self.assertIn("SATURATION_TRAP_8BIT_255KPA", map_trap["warning"])

        # Renault 21 11 / 21 12 decoding
        ren = protocol_engine.decode_renault_service_interval("1E 0C", "1C 20 00 B4")
        self.assertEqual(ren["configured_ceiling_km"], 30000)
        self.assertEqual(ren["remaining_km"], 7200)

    def test_05_knowledge_cache_and_protocol_catalog_single_load(self):
        from app.core.knowledge_engine import knowledge_engine
        from app.core.protocol_engine import ProtocolEngine

        dtc = knowledge_engine.lookup_dtc("P0171")
        self.assertTrue(dtc["found"])

        all_hits = knowledge_engine.search_all("dpf")
        self.assertGreater(len(all_hits["pids_dids"]) + len(all_hits["cases"]), 0)

        # Verify brand catalog returns identical cached dict object (no disk re-parse)
        c1 = ProtocolEngine._load_brand_catalog()
        c2 = ProtocolEngine._load_brand_catalog()
        self.assertIs(c1, c2)

    async def test_06_unified_tools_and_dev_agent_safety(self):
        from app.core.unified_tools import tool_registry
        from app.routers.dev_agent import execute_tool

        tools = tool_registry.list_tools()
        categories = {t["category"] for t in tools}
        for req_cat in ("vehicle", "ecu", "protocol", "vci", "diagnostic", "knowledge", "evidence", "research"):
            self.assertIn(req_cat, categories)

        decls = tool_registry.to_gemini_function_declarations()
        self.assertGreaterEqual(len(decls["functionDeclarations"]), 15)

        # Invoke zero-LLM tool via registry
        res = await tool_registry.invoke("resolve_vehicle", {"vehicle_text": "Porsche Cayenne 2015"})
        self.assertEqual(res["llm_calls"], 0)
        self.assertEqual(res["vehicle_plan"]["brand_key"], "vw_audi_porsche")

        # Dev Agent must block 04 clear DTCs via SafetyPolicyGuard
        class _DummyGW:
            nodes = {"Scanner_CAN": {"ws": object()}}
            last_response = {}

        blocked = await execute_tool("send_obd_query", {"query": "04"}, _DummyGW())
        self.assertEqual(blocked.get("error_code"), "SAFETY_BLOCKED")

    def test_07_vci_auto_selection_with_mock_adapter(self):
        from app.core.vci_manager import VCIManager

        mgr = VCIManager()
        fake = _FakeVCIAdapter(adapter_id="dbscar7_usb")
        mgr.register_adapter(fake)
        sel = mgr.select_vci("auto")
        self.assertTrue(sel["ok"])
        self.assertEqual(sel["active_adapter_id"], "dbscar7_usb")

    async def test_08_diagnosis_route_fast_path_zero_llm(self):
        from app.routers.diagnosis import inspect_telemetry
        from app.schemas import DiagnosticPayload

        # P0171 with static ramp telemetry should resolve deterministically with 0 tokens (no Gemini call)
        payload = DiagnosticPayload(
            oem_key="vw_group",
            can_telemetry={"active_dtcs": ["P0171"], "ltft_idle": 26.0, "stft_idle": 4.0, "stft_3500rpm": 8.0},
            scope_telemetry={"tooth_offset": 0},
        )
        with patch("app.routers.diagnosis.query_gemini_diagnostician") as mock_llm:
            resp = await inspect_telemetry(payload)
            mock_llm.assert_not_called()
        self.assertEqual(resp["source"], "LOCAL_DETERMINISTIC")
        self.assertEqual(resp["tokens_used"], 0)

    def test_09_dbscar7_driver_regression(self):
        from dbscar7.dbscar7 import (
            HOST_TO_VCI_HEADER,
            VCI_TO_HOST_HEADER,
            build_packet,
            parse_packet,
            decode_obd2_dtcs,
            validate_safe_vehicle_payload,
        )

        pkt = build_packet(b"\x40\x01", b"", counter=0x05)
        self.assertTrue(pkt.startswith(HOST_TO_VCI_HEADER))
        vci_resp = VCI_TO_HOST_HEADER + pkt[4:]
        parsed = parse_packet(vci_resp)
        self.assertIsNotNone(parsed)
        self.assertTrue(parsed.checksum_ok)
        self.assertEqual(parsed.cmd, b"\x40\x01")
        self.assertEqual(decode_obd2_dtcs(b"\x01\x71\x00\x00"), ["P0171"])
        ok, _ = validate_safe_vehicle_payload("04", allow_write=False)
        self.assertFalse(ok)


if __name__ == "__main__":
    unittest.main()
