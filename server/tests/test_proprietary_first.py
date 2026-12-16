"""Tests for vehicle-aware brand/era resolution and proprietary-first diagnostic priority."""

import asyncio
import json
from pathlib import Path
import sys

REPO_ROOT = Path(__file__).resolve().parents[2]
sys.path.insert(0, str(REPO_ROOT))

from server.app.core.protocol_engine import ProtocolEngine
import vlinker_diag


def test_all_brands_have_2000_plus_era_profiles():
    catalog_path = REPO_ROOT / "server" / "app" / "data" / "brand_pids_catalog.json"
    data = json.loads(catalog_path.read_text(encoding="utf-8"))
    assert len(data["brands"]) >= 11
    for bkey, binfo in data["brands"].items():
        eras = binfo.get("era_profiles", [])
        assert eras, f"{bkey} missing era_profiles"
        assert eras[0]["years"][0] <= 2000, f"{bkey} should cover from year 2000"
        for ep in eras:
            assert ep["proprietary_priority"][-1] == "OBD2_FALLBACK"
            assert ep["allowed_obd_pins"]


def test_resolve_vehicle_prevents_pointless_mux_switching():
    bmw_e46 = ProtocolEngine.resolve_vehicle_diagnostic_plan(vehicle_text="BMW E46 320i 2002")
    assert bmw_e46["resolved"] is True
    assert bmw_e46["brand_key"] == "bmw_mini"
    assert bmw_e46["primary_bus"] == "KLINE_MUX"
    assert bmw_e46["allowed_obd_pins"] == [7, 8]
    assert 6 in bmw_e46["blocked_mux_pins"]
    assert 1 in bmw_e46["blocked_mux_pins"]

    vw_mqb = ProtocolEngine.resolve_vehicle_diagnostic_plan(vehicle_text="VW Golf 2.0 TDI 2016")
    assert vw_mqb["resolved"] is True
    assert vw_mqb["brand_key"] == "vw_audi_porsche"
    assert vw_mqb["primary_bus"] == "CAN_11B_500K"
    assert vw_mqb["allowed_obd_pins"] == [6, 14]
    assert 7 in vw_mqb["blocked_mux_pins"]
    assert 8 in vw_mqb["blocked_mux_pins"]
    assert vw_mqb["protocol_priority"][0] == "UDS_10_03"
    assert vw_mqb["protocol_priority"][-1] == "OBD2_FALLBACK"

    sprinter_w910 = ProtocolEngine.resolve_vehicle_diagnostic_plan(vehicle_text="Mercedes Sprinter W910 2020")
    assert sprinter_w910["brand_key"] == "mercedes_benz"
    assert sprinter_w910["allowed_obd_pins"] == [6, 14]
    assert 9 in sprinter_w910["blocked_mux_pins"]

    mb_w203 = ProtocolEngine.resolve_vehicle_diagnostic_plan(vehicle_text="Mercedes W203 2004")
    assert mb_w203["brand_key"] == "mercedes_benz"
    assert mb_w203["primary_bus"] == "KLINE_MUX"
    assert set(mb_w203["allowed_obd_pins"]) == {7, 8, 9, 11, 12, 13}

    ford_2012 = ProtocolEngine.resolve_vehicle_diagnostic_plan(vehicle_text="Ford Focus 2012")
    assert ford_2012["brand_key"] == "ford"
    assert ford_2012["primary_bus"] == "CAN_11B_HS_MS"
    assert ford_2012["allowed_obd_pins"] == [6, 14, 3, 11]

    renault_2008 = ProtocolEngine.resolve_vehicle_diagnostic_plan(vehicle_text="Renault Megane 2008")
    assert renault_2008["brand_key"] == "renault_dacia"
    assert renault_2008["protocol_priority"][0] == "KWP_ON_CAN_10_C0"
    assert renault_2008["proprietary_commands"][0] == "10 C0"


def test_resolve_vehicle_by_vin_wmi_and_year():
    plan = ProtocolEngine.resolve_vehicle_diagnostic_plan(vin="WVWZZZAUZGW123456")
    assert plan["resolved"] is True
    assert plan["brand_key"] == "vw_audi_porsche"
    assert plan["year"] == 2016
    assert plan["allowed_obd_pins"] == [6, 14]


class _FakeVLinker:
    def __init__(self, kline: bool = False, proprietary_ok: bool = True):
        self.protocol = "5" if kline else "6"
        self.active_protocol_code = self.protocol
        self.active_protocol_name = "ISO 14230-4 KWP Fast" if kline else "ISO 15765-4 CAN 11/500"
        self.active_protocol_family = "KLINE" if kline else "CAN_11B"
        self.active_physical_pins = "Pino 7" if kline else "Pinos 6/14"
        self._kline = kline
        self._proprietary_ok = proprietary_ok
        self.sent_cmds = []

    @property
    def is_kline(self) -> bool:
        return self._kline

    def _update_protocol_state_from_code(self, dpn_raw: str, dp_text: str = "") -> None:
        pass

    async def set_can_target(self, tx_id: str, rx_id: str | None = None) -> None:
        self.sent_cmds.append(f"TARGET:{tx_id}->{rx_id}")

    async def restore_default_state(self) -> None:
        self.sent_cmds.append("RESTORE")

    def save_evidence_report(self, filename_prefix: str = "test") -> Path:
        return Path(f"/tmp/{filename_prefix}.json")

    async def cmd(self, command: str, timeout: float = 3.5, context: str = "") -> str:
        self.sent_cmds.append(command)
        if command == "ATRV":
            return "12.6V"
        if command == "ATDP":
            return self.active_protocol_name
        if command == "ATDPN":
            return f"A{self.protocol}"
        if not self._proprietary_ok and command in ("10 03", "22 F1 90", "22 F1 87", "19 02 FF", "1A 90", "1A 9B", "1A 80", "18 00 FF 00", "17 FF 00"):
            return "NO DATA"
        if command == "22 F1 90":
            return "62 F1 90 57 56 57"
        if command == "19 02 FF":
            return "59 02 FF"
        if command == "1A 90":
            return "5A 90 57 56 57"
        if command == "18 00 FF 00":
            return "58 00"
        if command == "09 02":
            return "49 02 01 57 56 57"
        if command == "03":
            return "43 00"
        return "OK"


def test_vlinker_handshake_can_proprietary_first_no_obd2_when_ok():
    vl = _FakeVLinker(kline=False, proprietary_ok=True)
    plan = ProtocolEngine.resolve_vehicle_diagnostic_plan(vehicle_text="VW Golf 2016")
    res = asyncio.run(vlinker_diag.run_quick_handshake(vl, vehicle_plan=plan))
    assert res["communication_mode"] == "PROPRIETARY"
    assert "22 F1 90" in vl.sent_cmds
    assert "19 02 FF" in vl.sent_cmds
    assert "09 02" not in vl.sent_cmds
    assert "03" not in vl.sent_cmds


def test_vlinker_handshake_can_falls_back_to_obd2_only_on_failure():
    vl = _FakeVLinker(kline=False, proprietary_ok=False)
    plan = ProtocolEngine.resolve_vehicle_diagnostic_plan(vehicle_text="VW Golf 2016")
    res = asyncio.run(vlinker_diag.run_quick_handshake(vl, vehicle_plan=plan))
    assert res["communication_mode"] == "OBD2_FALLBACK"
    assert vl.sent_cmds.index("22 F1 90") < vl.sent_cmds.index("09 02")
    assert vl.sent_cmds.index("19 02 FF") < vl.sent_cmds.index("03")


def test_vlinker_handshake_kline_proprietary_first():
    vl = _FakeVLinker(kline=True, proprietary_ok=True)
    plan = ProtocolEngine.resolve_vehicle_diagnostic_plan(vehicle_text="VW Golf 2002")
    res = asyncio.run(vlinker_diag.run_quick_handshake(vl, vehicle_plan=plan))
    assert res["communication_mode"] == "PROPRIETARY"
    assert "10 89" in vl.sent_cmds
    assert "1A 90" in vl.sent_cmds
    assert "18 00 FF 00" in vl.sent_cmds
    assert "09 02" not in vl.sent_cmds
    assert "03" not in vl.sent_cmds


def test_vlinker_limitations_and_adapter_recommendation():
    w639 = ProtocolEngine.resolve_vehicle_diagnostic_plan(vehicle_text="Mercedes Vito W639 2005")
    vlim_w639 = ProtocolEngine.check_vlinker_limitations(w639)
    assert vlim_w639["partial_coverage"] is True
    assert "DBScar VII" in (vlim_w639["recommended_adapter"] or "")
    assert any("W639" in w for w in vlim_w639["warnings"])

    e46 = ProtocolEngine.resolve_vehicle_diagnostic_plan(vehicle_text="BMW E46 2002")
    vlim_e46_pin8 = ProtocolEngine.check_vlinker_limitations(e46, target_pin=8)
    assert vlim_e46_pin8["blocked"] is True
    assert vlim_e46_pin8["vlinker_supported"] is False
    assert "DBScar VII" in (vlim_e46_pin8["recommended_adapter"] or "")


def test_dual_adapter_recommendation():
    w639 = ProtocolEngine.resolve_vehicle_diagnostic_plan(vehicle_text="Mercedes Vito W639 2005")
    assert ProtocolEngine.recommend_adapter(w639)["primary_adapter"] == "DBSCAR7"

    e46 = ProtocolEngine.resolve_vehicle_diagnostic_plan(vehicle_text="BMW E46 2002")
    assert ProtocolEngine.recommend_adapter(e46)["primary_adapter"] == "DBSCAR7"

    transit = ProtocolEngine.resolve_vehicle_diagnostic_plan(vehicle_text="Ford Transit 2001")
    assert ProtocolEngine.recommend_adapter(transit)["primary_adapter"] == "VLINKER_MC"

    l494 = ProtocolEngine.resolve_vehicle_diagnostic_plan(vehicle_text="Range Rover L494 2015")
    assert ProtocolEngine.recommend_adapter(l494)["primary_adapter"] == "VLINKER_MC"


