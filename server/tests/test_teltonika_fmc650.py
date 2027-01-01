"""
test_teltonika_fmc650.py — Testes Realistas do Módulo Teltonika FMC650 (Caminhões Europeus)
Cobre:
  1. Decodificação binária real Codec 8 Extended (0x8E) com AVL IDs de 2 bytes e NX variable-length
  2. Detecção crítica de pressão de óleo (SPN 100 FMI 1 + Luz Vermelha no painel -> CRITICO_PARADA)
  3. Detecção de DM1 em HEX-encoded ASCII (SPN 110 FMI 0 superaquecimento)
  4. Alerta preventivo de AdBlue baixo + DPF (evita bloqueio 20 km/h em rota)
  5. Caminhão saudável sem falsos positivos
  6. Endpoints HTTP FastAPI (/api/fleet/teltonika/fmc650/*)
"""

from __future__ import annotations

import struct
from fastapi.testclient import TestClient

from app.core.teltonika_fmc650 import (
    decode_dm_list,
    decode_telltale_block,
    evaluate_truck_telemetry,
    parse_codec8e_packet,
)
from app.main import app


def _build_codec8e_sample(
    lat: float = 42.5987,
    lon: float = -5.5671,
    speed_kmh: int = 86,
    io_1b: dict[int, int] | None = None,
    io_4b: dict[int, int] | None = None,
    io_nx: dict[int, bytes] | None = None,
) -> str:
    io_1b = io_1b or {}
    io_4b = io_4b or {}
    io_nx = io_nx or {}
    total_io = len(io_1b) + len(io_4b) + len(io_nx)

    body = bytearray()
    body.append(0x8E)  # Codec 8 Extended
    body.append(1)     # 1 AVL record
    body.extend(struct.pack(">Q", 1798798800000))  # timestamp ms
    body.append(2)     # high priority
    body.extend(struct.pack(">iiHHBH", int(lon * 1e7), int(lat * 1e7), 840, 90, 12, speed_kmh))
    body.extend(struct.pack(">HH", 10494, total_io))

    # 1-byte IOs
    body.extend(struct.pack(">H", len(io_1b)))
    for k, v in io_1b.items():
        body.extend(struct.pack(">HB", k, v))
    # 2-byte IOs (0)
    body.extend(struct.pack(">H", 0))
    # 4-byte IOs
    body.extend(struct.pack(">H", len(io_4b)))
    for k, v in io_4b.items():
        body.extend(struct.pack(">HI", k, v))
    # 8-byte IOs (0)
    body.extend(struct.pack(">H", 0))
    # NX variable-length IOs
    body.extend(struct.pack(">H", len(io_nx)))
    for k, raw in io_nx.items():
        body.extend(struct.pack(">HH", k, len(raw)))
        body.extend(raw)

    body.append(1)  # trailing record count
    packet = b"\x00\x00\x00\x00" + struct.pack(">I", len(body)) + bytes(body) + b"\x00\x00\x00\x00"
    return packet.hex().upper()


def test_codec8e_binary_packet_critical_oil_pressure_and_red_lamp():
    # Bloco 0 Telltale: bit index 6 = engine_oil_pressure -> valor 1 (RED) << (6*3)
    oil_red_block0 = 1 << (6 * 3)
    raw_hex = _build_codec8e_sample(
        io_1b={10349: 1, 10455: 62},  # MIL RED, AdBlue 62%
        io_4b={10428: oil_red_block0},
        io_nx={10494: b"100:1:4"},    # SPN 100 FMI 1 OC 4 (Pressão de óleo crítica!)
    )
    parsed = parse_codec8e_packet(raw_hex)
    assert parsed["codec_id"] == "0x8E"
    assert parsed["records_count"] == 1
    rec = parsed["records"][0]
    assert abs(rec["gps"]["lat"] - 42.5987) < 0.001
    assert rec["io"][10494] == "100:1:4"

    diag = evaluate_truck_telemetry(rec["io"], truck_info={"brand": "Scania R450", "plate": "1234-LZN"})
    assert diag["severity"] == "CRITICO_PARADA"
    assert diag["engine_risk_score"] >= 80
    assert any(f["spn"] == 100 and f["fmi"] == 1 for f in diag["active_dm1"])
    assert any(l["lamp"] == "engine_oil_pressure" and l["state"] == "RED" for l in diag["active_telltales"])
    assert any("15.000" in d for d in diag["estimated_damage_prevented"])


def test_hex_encoded_ascii_dm1_overheat_detection():
    # "110:0:2" em HEX-ASCII -> SPN 110 FMI 0 (Superaquecimento severo)
    hex_dm1 = b"110:0:2".hex().upper()
    decoded = decode_dm_list(hex_dm1)
    assert len(decoded) == 1
    assert decoded[0]["spn"] == 110
    assert decoded[0]["fmi"] == 0

    diag = evaluate_truck_telemetry({"10494": hex_dm1, "115": 112})
    assert diag["severity"] == "CRITICO_PARADA"
    assert any(a["code"] == "COOLANT_OVERHEAT" for a in diag["alerts"])


def test_preventive_adblue_and_dpf_warning_european_truck():
    # Bloco 1: lamp 1 (dpf_exhaust_filter) = 2 (YELLOW)
    dpf_yellow_block1 = 2 << (1 * 3)
    diag = evaluate_truck_telemetry(
        {
            "10494": "3719:16:2",  # DPF Soot Load moderately severe
            "10429": dpf_yellow_block1,
            "10349": 2,            # MIL Yellow
            "10455": 8,            # AdBlue 8%
            "115": 90,             # Coolant normal
        },
        truck_info={"brand": "Volvo FH500"},
    )
    assert diag["severity"] == "PREVENTIVA"
    assert any(a["code"] == "ADBLUE_LOW" for a in diag["alerts"])
    assert any(l["lamp"] == "dpf_exhaust_filter" and l["state"] == "YELLOW" for l in diag["active_telltales"])


def test_healthy_european_truck_zero_false_positives():
    diag = evaluate_truck_telemetry({"10349": 0, "10428": 0, "10429": 0, "10455": 82, "115": 87})
    assert diag["severity"] == "SAUDAVEL"
    assert diag["engine_risk_score"] == 0
    assert diag["health_score"] == 100
    assert diag["alerts"] == []


def test_fastapi_teltonika_fmc650_endpoints_e2e():
    client = TestClient(app)

    r_ref = client.get("/api/fleet/teltonika/fmc650/reference")
    assert r_ref.status_code == 200
    assert "Codec 8 Extended" in r_ref.json()["required_protocol"]
    assert r_ref.json()["verification_command_sms_gprs"] == "scanfms"

    r_io = client.post(
        "/api/fleet/teltonika/fmc650/ingest-io",
        json={"io_elements": {"10494": "100:1:2", "10349": 1}, "truck_info": {"brand": "Mercedes Actros"}},
    )
    assert r_io.status_code == 200
    assert r_io.json()["severity"] == "CRITICO_PARADA"

    raw_hex = _build_codec8e_sample(io_1b={10349: 2, 10455: 9}, io_nx={10494: b"1761:18:1"})
    r_c8e = client.post(
        "/api/fleet/teltonika/fmc650/parse-codec8e",
        json={"raw_hex": raw_hex, "truck_info": {"brand": "MAN TGX"}},
    )
    assert r_c8e.status_code == 200
    assert r_c8e.json()["packet"]["codec_id"] == "0x8E"
    assert r_c8e.json()["diagnosis"]["severity"] == "PREVENTIVA"


def test_operational_tags_red_orange_yellow_green_matrix():
    # 🔴 VERMELHA: Pressão de óleo crítica ou freio pneumático -> PARAR IMEDIATAMENTE
    r_red = evaluate_truck_telemetry({10494: "100:1:1", 115: 108})
    assert r_red["operational_tag"] == "VERMELHA"
    assert r_red["must_stop_immediately"] is True
    assert r_red["can_finish_shift"] is False

    r_brake = evaluate_truck_telemetry({10494: "117:1:1"})
    assert r_brake["operational_tag"] == "VERMELHA"
    assert r_brake["must_stop_immediately"] is True

    # 🟠 LARANJA: Ir DIRETO ao taller autorizado (injetor SPN 651, temp 101°C, AdBlue 4%, tensão 23.8V)
    r_inj = evaluate_truck_telemetry({10494: "651:5:1"})
    assert r_inj["operational_tag"] == "LARANJA"
    assert r_inj["must_stop_immediately"] is False
    assert r_inj["authorized_workshop_required"] is True
    assert r_inj["can_finish_shift"] is False

    r_hot = evaluate_truck_telemetry({115: 101.0})
    assert r_hot["operational_tag"] == "LARANJA"

    r_adblue_crit = evaluate_truck_telemetry({10455: 4.0})
    assert r_adblue_crit["operational_tag"] == "LARANJA"

    r_volt = evaluate_truck_telemetry({66: 23800})  # 23.8V em sistema 24V
    assert r_volt["operational_tag"] == "LARANJA"

    # 🟡 AMARELA: Pode terminar o turno e levar ao taller (AdBlue 12%, EGR SPN 27, temp 96°C, pastilha YELLOW)
    r_yel_adb = evaluate_truck_telemetry({10455: 12.0})
    assert r_yel_adb["operational_tag"] == "AMARELA"
    assert r_yel_adb["can_finish_shift"] is True
    assert r_yel_adb["authorized_workshop_required"] is False

    r_yel_egr = evaluate_truck_telemetry({10494: "27:7:1"})
    assert r_yel_egr["operational_tag"] == "AMARELA"
    assert r_yel_egr["can_finish_shift"] is True

    r_yel_pad = evaluate_truck_telemetry({10430: 2 << (2 * 3)})  # brake_pad_wear YELLOW
    assert r_yel_pad["operational_tag"] == "AMARELA"
    assert r_yel_pad["can_finish_shift"] is True

    # 🟢 VERDE: Operação normal
    r_ok = evaluate_truck_telemetry({115: 87.0, 10455: 75.0, 66: 27800})
    assert r_ok["operational_tag"] == "VERDE"
    assert r_ok["can_finish_shift"] is True
