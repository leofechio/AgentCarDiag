"""
test_dbscar7_integration.py — Automated Unit, Simulated & Live Hardware Test Suite
for Launch DBScar VII Driver & Unified VCI Abstraction in AgentCarDiag.

Covers all Section 9 validation requirements:
- VCI detection (USB VID/PID 03EB:2404)
- Framing & XOR seed 0x08 checksum + fragmented stream assembly
- Initialization & handshake (21 01, 21 03, 21 05, 40 01)
- Connection, disconnection & reconnection
- Timeouts
- Invalid/corrupted/truncated packets
- Unexpected VCI responses (including 67 04 cold-boot auth state)
- Safety Policy Guard (read-only enforcement, blocking flash & write/clear commands)
- Simulated vehicle communication (PID 010C/010B, VIN 0902, DTCs 03, K-Line 5-baud 60 09)
- Unified VCIManager auto/manual hardware switching + FastAPI /api/platform/vci/* routes
- Real USB hardware smoke test (executes automatically when DBScar VII is connected)
"""

from __future__ import annotations

from pathlib import Path
import sys
from typing import Callable, Dict, List, Optional
import pytest
from starlette.testclient import TestClient

REPO_ROOT = Path(__file__).resolve().parents[2]
if str(REPO_ROOT) not in sys.path:
    sys.path.insert(0, str(REPO_ROOT))

from dbscar7.dbscar7 import (
    DBScarAuthRequiredError,
    DBScarChecksumError,
    DBScarConnectionError,
    DBScarProtocolError,
    DBScarSafetyBlockedError,
    DBScarTimeoutError,
    DBScarVII,
    VCI_TO_HOST_HEADER,
    build_packet,
    calc_checksum,
    decode_obd2_dtcs,
    decode_vin_bytes,
    find_dbscar_port,
    parse_kline_5baud_keywords,
    parse_packet,
    parse_voltage_mv,
)
from app.main import app
from app.core.vci_manager import vci_manager, DBScarVIIVCIAdapter


# ─── Helper: Build Valid VCI -> Host Response Frames ──────────────────────────

def make_vci_response(cmd: bytes, data: bytes = b"", counter: int = 1, corrupt_checksum: bool = False) -> bytes:
    payload_len = 1 + len(cmd) + len(data)
    length_bytes = payload_len.to_bytes(2, "big")
    cs = calc_checksum(length_bytes, counter, cmd, data)
    if corrupt_checksum:
        cs ^= 0xFF
    return VCI_TO_HOST_HEADER + length_bytes + bytes([counter & 0xFF]) + cmd + data + bytes([cs])


def encode_lp_strings(strings: List[str]) -> bytes:
    out = bytearray()
    for s in strings:
        raw = s.encode("ascii") + b"\x00"
        out.extend(len(raw).to_bytes(2, "big"))
        out.extend(raw)
    return bytes(out)


class FakeSerialPort:
    """Deterministic in-memory USB CDC serial emulator for DBScar VII tests."""

    def __init__(
        self,
        responder: Callable[[bytes], bytes],
        chunk_size: int = 64,
        fail_open_times: int = 0,
    ) -> None:
        self._responder = responder
        self._chunk_size = chunk_size
        self._fail_open_times = fail_open_times
        self.is_open = True
        self.dtr = False
        self.rts = False
        self._rx_buffer = bytearray()
        self.written_packets: List[bytes] = []

    @property
    def in_waiting(self) -> int:
        return min(len(self._rx_buffer), self._chunk_size)

    def write(self, data: bytes) -> int:
        self.written_packets.append(data)
        reply = self._responder(data)
        if reply:
            self._rx_buffer.extend(reply)
        return len(data)

    def flush(self) -> None:
        pass

    def read(self, size: int = 1) -> bytes:
        if not self._rx_buffer:
            return b""
        n = min(size, self._chunk_size, len(self._rx_buffer))
        chunk = bytes(self._rx_buffer[:n])
        del self._rx_buffer[:n]
        return chunk

    def reset_input_buffer(self) -> None:
        self._rx_buffer.clear()

    def close(self) -> None:
        self.is_open = False


def build_simulated_vci_responder(authenticated: bool = True, prefix_noise: bytes = b"") -> Callable[[bytes], bytes]:
    """Simulate a DBScar VII V20.61 responder with optional cold-boot `67 04` or authenticated ECU."""

    def responder(tx_pkt: bytes) -> bytes:
        counter = tx_pkt[6]
        cmd = tx_pkt[7:9]
        data = tx_pkt[9:-1]

        if cmd == b"\x21\x01":
            mode = b"\x01" if authenticated else b"\x00"
            return prefix_noise + make_vci_response(b"\x61\x01", mode, counter=counter)

        if cmd == b"\x21\x03":
            payload = encode_lp_strings(["59384b323230383134343038", "988430843570"])
            return prefix_noise + make_vci_response(b"\x61\x03", payload, counter=counter)

        if cmd == b"\x21\x05":
            payload = encode_lp_strings(["V1.22.004", "V20.61", "V02.24", "V03.00"])
            return prefix_noise + make_vci_response(b"\x61\x05", payload, counter=counter)

        if cmd == b"\x27\x01":
            if not authenticated:
                return prefix_noise + make_vci_response(b"\x67\x04", b"", counter=counter)
            sub = data[:2]
            if sub == b"\x40\x01":
                # 12.64 V (12640 mV = 0x3160)
                return prefix_noise + make_vci_response(b"\x67\x01", b"\x00\x02\x31\x60", counter=counter)
            if sub in (b"\x60\x1E", b"\x60\x02", b"\x62\x1A"):
                return prefix_noise + make_vci_response(b"\x67\x01", b"\x00", counter=counter)
            if sub == b"\x60\x09":
                # Simulated VAG KWP2000 5-baud init keywords EF 8F + 11.935 V (0x2E9F)
                return prefix_noise + make_vci_response(
                    b"\x67\x01", b"\x00\x02\x02\xEF\x8F\x2E\x9F", counter=counter
                )
            if sub == b"\x62\x15":
                vin_payload = b"WV2ZZZ7HZGH043133"
                return prefix_noise + make_vci_response(b"\x67\x01", vin_payload, counter=counter)
            if sub == b"\x62\x2A":
                # ISO15765 payload starts at offset 2 + 4(tx) + 4(rx) + 2(len) = 12
                obd_req = data[12:]
                if obd_req == b"\x01\x0C":
                    # RPM = 1850.0 -> (1850 * 4) = 7400 = 0x1CE8
                    return prefix_noise + make_vci_response(b"\x67\x01", b"\x41\x0C\x1C\xE8", counter=counter)
                if obd_req == b"\x01\x0B":
                    # 255 kPa saturation trap test
                    return prefix_noise + make_vci_response(b"\x67\x01", b"\x41\x0B\xFF", counter=counter)
                if obd_req == b"\x09\x02":
                    return prefix_noise + make_vci_response(
                        b"\x67\x01", b"\x49\x02\x01" + b"WV2ZZZ7HZGH043133", counter=counter
                    )
                if obd_req == b"\x03":
                    # Mode 03 DTCs: P0299 (02 99) and U0100 (C1 00)
                    return prefix_noise + make_vci_response(
                        b"\x67\x01", b"\x43\x02\x02\x99\xC1\x00", counter=counter
                    )
            return prefix_noise + make_vci_response(b"\x67\x01", b"\x00", counter=counter)

        return make_vci_response(b"\x67\x01", b"", counter=counter)

    return responder


# ─── 1. Framing, Checksum & Decoding Unit Tests ───────────────────────────────

def test_packet_build_parse_and_checksum():
    pkt = build_packet(b"\x21\x03", b"", counter=0x01)
    assert pkt[:4] == b"\x55\xAA\xF0\xF8"
    assert pkt[4:6] == b"\x00\x03"
    assert pkt[6] == 0x01
    assert pkt[7:9] == b"\x21\x03"
    # Verify XOR seed 0x08 manually: 0x08 ^ 0x00 ^ 0x03 ^ 0x01 ^ 0x21 ^ 0x03 = 0x28
    assert pkt[-1] == 0x28

    raw_resp = make_vci_response(b"\x61\x01", b"\x00", counter=1)
    parsed = parse_packet(raw_resp)
    assert parsed is not None
    assert parsed.checksum_ok is True
    assert parsed.cmd == b"\x61\x01"
    assert parsed.data == b"\x00"


def test_obd_decoders_vin_dtcs_keywords_voltage():
    assert decode_vin_bytes(b"\x49\x02\x01WV2ZZZ7HZGH043133") == "WV2ZZZ7HZGH043133"
    assert decode_obd2_dtcs(b"\x43\x02\x02\x99\xC1\x00") == ["P0299", "U0100"]
    assert decode_obd2_dtcs(b"\x43\x00\x00\x00") == []

    v_resp = parse_packet(make_vci_response(b"\x67\x01", b"\x00\x02\x31\x60", counter=1))
    assert parse_voltage_mv(v_resp) == 12640

    kw_resp = parse_packet(make_vci_response(b"\x67\x01", b"\x00\x02\x02\xEF\x8F\x2E\x9F", counter=1))
    kw = parse_kline_5baud_keywords(kw_resp)
    assert kw["ok"] is True
    assert kw["keywords"] == "EF 8F"
    assert kw["protocol_hint"] == "VAG_KWP2000"
    assert kw["voltage_mv"] == 11935


# ─── 2. Connection, Init, Fragmented Stream, Timeout, Invalid & Unexpected ────

def test_dbscar7_init_and_fragmented_stream_with_leading_noise():
    # Deliver 3 bytes at a time with garbage prefix to validate streaming frame resync
    factory = lambda **kw: FakeSerialPort(
        build_simulated_vci_responder(authenticated=True, prefix_noise=b"\x00\xFF\x12"),
        chunk_size=3,
    )
    with DBScarVII(port="SIM0", serial_factory=factory) as vci:
        init = vci.initialize()
        assert init["connected"] is True
        assert init["serial_number"] == "988430843570"
        assert init["chip_id"] == "59384b323230383134343038"
        assert init["firmware_versions"] == ["V1.22.004", "V20.61", "V02.24", "V03.00"]
        assert init["bus_ready"] is True
        assert init["battery_voltage_v"] == 12.64
        assert init["checksums_ok"] is True
        assert len(vci.evidence_log) >= 4


def test_dbscar7_cold_boot_6704_detection():
    factory = lambda **kw: FakeSerialPort(build_simulated_vci_responder(authenticated=False))
    with DBScarVII(port="SIM_COLD", serial_factory=factory) as vci:
        init = vci.initialize()
        assert init["serial_number"] == "988430843570"
        assert init["work_mode"]["mode_byte"] == 0x00
        assert init["work_mode"]["authenticated_session_active"] is False
        assert init["bus_ready"] is False
        assert "67 04" in init["bus_status_note"]

        with pytest.raises(DBScarAuthRequiredError):
            vci.read_voltage_mv()


def test_dbscar7_timeout_handling():
    factory = lambda **kw: FakeSerialPort(lambda _pkt: b"")
    with DBScarVII(port="SIM_SILENT", timeout=0.08, serial_factory=factory) as vci:
        with pytest.raises(DBScarTimeoutError):
            vci.send_command(b"\x21\x03", wait_s=0.08, raise_on_timeout=True)
        assert vci.evidence_log[-1].result == "TIMEOUT"


def test_dbscar7_invalid_checksum_and_truncated_packet():
    bad_cs_factory = lambda **kw: FakeSerialPort(
        lambda pkt: make_vci_response(b"\x61\x01", b"\x00", counter=pkt[6], corrupt_checksum=True)
    )
    with DBScarVII(port="SIM_BADCS", serial_factory=bad_cs_factory) as vci:
        with pytest.raises(DBScarChecksumError):
            vci.send_command(b"\x21\x01")
        assert vci.evidence_log[-1].result == "CHECKSUM_ERROR"

    trunc_factory = lambda **kw: FakeSerialPort(lambda _pkt: b"\x55\xAA\xF8\xF0\x00\x20\x01\x61")
    with DBScarVII(port="SIM_TRUNC", timeout=0.08, serial_factory=trunc_factory) as vci:
        with pytest.raises(DBScarProtocolError):
            vci.send_command(b"\x21\x03", wait_s=0.08)
        assert vci.evidence_log[-1].result == "INVALID_PACKET"


def test_dbscar7_disconnect_and_reconnect():
    attempts = {"count": 0}

    def flaky_factory(**kw):
        attempts["count"] += 1
        if attempts["count"] == 2:
            raise OSError("Simulated transient USB disconnect")
        return FakeSerialPort(build_simulated_vci_responder(authenticated=True))

    vci = DBScarVII(port="SIM_FLAKY", serial_factory=flaky_factory)
    vci.open()
    assert vci.is_connected is True
    vci.close()
    assert vci.is_connected is False

    # First reconnect attempt fails, second succeeds
    vci.reconnect(retries=2, delay_s=0.01)
    assert vci.is_connected is True
    assert vci.get_adapter_info()["serial_number"] == "988430843570"
    vci.close()


# ─── 3. Safety Policy Guard Enforcement ───────────────────────────────────────

def test_dbscar7_safety_guard_blocks_flash_cert_and_write_commands():
    factory = lambda **kw: FakeSerialPort(build_simulated_vci_responder(authenticated=True))
    with DBScarVII(port="SIM_SAFE", serial_factory=factory, read_only=True) as vci:
        # Block firmware flash commands (24 xx)
        with pytest.raises(DBScarSafetyBlockedError):
            vci.send_command(b"\x24\x01", b"\x00\x01")
        # Block security cert injection (60 28)
        with pytest.raises(DBScarSafetyBlockedError):
            vci.send_legacy_cmd(b"\x60\x28\x01\x02")
        # Block DTC clear (04 / 14 FF FF FF) and ECU write (2E / 31 / 34)
        for forbidden_hex in ("04", "14FFFFFF", "2EF19001", "31010501", "340044"):
            with pytest.raises(DBScarSafetyBlockedError):
                vci.iso15765_send_recv(0x7E0, 0x7E8, bytes.fromhex(forbidden_hex))


# ─── 4. Unified VCI Abstraction & Simulated Vehicle OBD-II Reads ──────────────

def test_unified_vci_adapter_simulated_vehicle_reads():
    sim_adapter = DBScarVIIVCIAdapter(
        adapter_id="dbscar7_sim",
        transport="USB_CDC_SERIAL",
        port="SIM_VEHICLE",
        serial_factory=lambda **kw: FakeSerialPort(build_simulated_vci_responder(authenticated=True)),
    )
    assert sim_adapter.detect()["available"] is True
    init_res = sim_adapter.initialize()
    assert init_res["ok"] is True
    assert init_res["bus_ready"] is True

    proto_res = sim_adapter.select_protocol("ISO_15765_4_CAN_11B_500K", obd_pin=6)
    assert proto_res["ok"] is True

    # Read RPM (010C) -> decoded by ProtocolEngine to 1850.0 RPM
    rpm_res = sim_adapter.read_pid("010C")
    assert rpm_res["ok"] is True
    assert rpm_res["decoded"]["value"] == 1850.0
    assert rpm_res["decoded"]["unit"] == "RPM"

    # Read MAP (010B) -> triggers AgentCarDiag 255 kPa saturation trap warning!
    map_res = sim_adapter.read_pid("010B")
    assert map_res["ok"] is True
    assert map_res["decoded"]["value"] == 255.0
    assert "SATURATION_TRAP_8BIT_255KPA" in (map_res["decoded"]["warning"] or "")

    # Read VIN (Mode 09 PID 02)
    vin_res = sim_adapter.read_vin()
    assert vin_res["ok"] is True
    assert vin_res["vin"] == "WV2ZZZ7HZGH043133"

    # Read DTCs (Mode 03)
    dtc_res = sim_adapter.read_dtcs()
    assert dtc_res["ok"] is True
    assert dtc_res["dtcs"] == ["P0299", "U0100"]

    # Disconnect cleanly
    disc = sim_adapter.disconnect()
    assert disc["connected"] is False


# ─── 5. FastAPI /api/platform/vci/* Integration Tests ─────────────────────────

def test_platform_vci_api_endpoints_and_hardware_switching():
    client = TestClient(app, client=("127.0.0.1", 50000))

    # Register simulated DBScar adapter to test full API lifecycle deterministically
    sim_adapter = DBScarVIIVCIAdapter(
        adapter_id="dbscar7_sim_api",
        transport="USB_CDC_SERIAL",
        port="SIM_API",
        serial_factory=lambda **kw: FakeSerialPort(build_simulated_vci_responder(authenticated=True)),
    )
    vci_manager.register_adapter(sim_adapter)

    # 1. Discover
    r_disc = client.get("/api/platform/vci/discover")
    assert r_disc.status_code == 200
    assert "interfaces" in r_disc.json()
    assert "dbscar7_usb" in r_disc.json()["interfaces"]

    # 2. Manual select -> dbscar7_sim_api
    r_sel = client.post("/api/platform/vci/select", json={"adapter_id": "dbscar7_sim_api"})
    assert r_sel.status_code == 200
    assert r_sel.json()["active_adapter_id"] == "dbscar7_sim_api"

    # 3. Connect & initialize
    r_conn = client.post("/api/platform/vci/connect")
    assert r_conn.status_code == 200
    assert r_conn.json()["serial_number"] == "988430843570"

    # 4. Read-only OBD PID & VIN via unified API
    r_pid = client.post("/api/platform/vci/obd/read", json={"operation": "pid", "payload_hex": "010C"})
    assert r_pid.status_code == 200
    assert r_pid.json()["decoded"]["value"] == 1850.0

    r_vin = client.post("/api/platform/vci/obd/read", json={"operation": "vin"})
    assert r_vin.status_code == 200
    assert r_vin.json()["vin"] == "WV2ZZZ7HZGH043133"

    # 5. Safety policy MUST reject write/clear requests with HTTP 403
    r_block = client.post("/api/platform/vci/obd/read", json={"operation": "raw", "payload_hex": "14FFFFFF"})
    assert r_block.status_code == 403

    # 6. Switch manually to vlinker_ble without changing diagnostic code
    r_sw = client.post("/api/platform/vci/select", json={"adapter_id": "vlinker_ble"})
    assert r_sw.status_code == 200
    assert r_sw.json()["active_adapter_id"] == "vlinker_ble"

    # Cleanup
    sim_adapter.disconnect()


# ─── 6. Real Hardware Smoke Test (Runs Automatically When Plugged In) ─────────

def test_real_dbscar7_usb_hardware_when_connected():
    port = find_dbscar_port()
    if not port:
        pytest.skip("DBScar VII USB (VID 0x03EB / PID 0x2404) não está conectado nesta bancada.")

    with DBScarVII(port=port, read_only=True) as vci:
        init = vci.initialize()
        assert init["connected"] is True
        assert init["checksums_ok"] is True
        assert init["serial_number"] == "988430843570"
        assert "V20.61" in (init["firmware_versions"] or [])
        assert init["work_mode"]["mode_byte"] is not None


# ─── 7. Workshop Skill & Multi-Brand PID Catalog Verification ─────────────────

def test_workshop_skill_and_brand_pid_catalog_integrity():
    import json
    import subprocess

    skill_md = REPO_ROOT / ".agents" / "skills" / "agentcardiag-workshop" / "SKILL.md"
    catalog_json = REPO_ROOT / "server" / "app" / "data" / "brand_pids_catalog.json"
    pid_lookup = REPO_ROOT / ".agents" / "skills" / "agentcardiag-workshop" / "scripts" / "pid_lookup.py"

    assert skill_md.exists()
    content = skill_md.read_text(encoding="utf-8")
    assert "name: agentcardiag-workshop" in content

    catalog = json.loads(catalog_json.read_text(encoding="utf-8"))
    assert len(catalog["standard_obd2_mode01"]) >= 35
    assert len(catalog["standard_uds_dids"]) >= 10
    assert len(catalog["brands"]) >= 10

    # Verify CLI lookup for brand & DBScar VII multiplexer pin 8 (BMW E46 -> IO 0x03)
    res_brand = subprocess.run([sys.executable, str(pid_lookup), "--brand", "vw", "--json"], capture_output=True, text=True, check=True)
    vw_data = json.loads(res_brand.stdout)
    assert any(p["cmd"] == "22 20 BD" for p in vw_data["pids_dids"])

    res_mux = subprocess.run([sys.executable, str(pid_lookup), "--mux-pin", "8", "--json"], capture_output=True, text=True, check=True)
    mux_data = json.loads(res_mux.stdout)
    assert mux_data["dbscar7_subpayload_hex"] == "60 1E 00 01 03"

