"""
test_teltonika_sprint1_tcp.py — Testes E2E da Sprint 1 (Teltonika FMC650):
  1. Handshake TCP real (IMEI inválido -> 0x00; IMEI válido 15 dígitos -> 0x01)
  2. Recepção real de pacote binário Codec 8 Extended com falha crítica (SPN 100 FMI 1 + luz vermelha)
  3. ACK binário oficial Teltonika (4 bytes big-endian = 1 registro)
  4. Alerta instantâneo formatado (PARAR EM SEGURANÇA + € dano evitado + link Laudo)
  5. Geração automática de Laudo Pré-Oficina + renderização HTML segura
  6. Proteção contra pacote gigante (> 64KB) sem derrubar o servidor
  7. Endpoints HTTP /status e /pre-workshop-report via FastAPI
"""

from __future__ import annotations

import asyncio
import struct
import pytest
from fastapi.testclient import TestClient

from app.core.teltonika_tcp_server import TeltonikaTCPServer
from app.main import app
from app.routers.reports import render_report_html
from tests.test_teltonika_fmc650 import _build_codec8e_sample


@pytest.mark.asyncio
async def test_tcp_invalid_imei_rejected_with_zero_byte():
    srv = TeltonikaTCPServer(host="127.0.0.1", port=0)
    port = await srv.start()
    try:
        reader, writer = await asyncio.open_connection("127.0.0.1", port)
        bad_imei = b"BAD-IMEI-12345"
        writer.write(struct.pack(">H", len(bad_imei)) + bad_imei)
        await writer.drain()
        ack = await asyncio.wait_for(reader.readexactly(1), timeout=3)
        assert ack == b"\x00"
        writer.close()
        await writer.wait_closed()
    finally:
        await srv.stop()


@pytest.mark.asyncio
async def test_tcp_full_fmc650_flow_ack_instant_alert_and_auto_pre_workshop_report():
    saved_reports = []
    dispatched_alerts = []

    async def fake_save_report(report_dict):
        rid = f"REP-FMC650-{len(saved_reports) + 1}"
        rec = dict(report_dict, id=rid)
        saved_reports.append(rec)
        return rec

    async def fake_dispatch(msg, incident):
        dispatched_alerts.append((msg, incident))
        return True

    srv = TeltonikaTCPServer(
        host="127.0.0.1",
        port=0,
        report_saver=fake_save_report,
        alert_dispatcher=fake_dispatch,
    )
    port = await srv.start()
    try:
        reader, writer = await asyncio.open_connection("127.0.0.1", port)
        imei = b"352093081234567"
        writer.write(struct.pack(">H", len(imei)) + imei)
        await writer.drain()
        imei_ack = await asyncio.wait_for(reader.readexactly(1), timeout=3)
        assert imei_ack == b"\x01"

        # Envia pacote binário Codec 8E real: SPN 100 FMI 1 (pressão de óleo) + luz vermelha FMS bloco 0
        raw_hex = _build_codec8e_sample(
            io_1b={10349: 1, 115: 108},
            io_4b={10428: 1 << (0 * 3)},  # engine_oil_pressure RED
            io_nx={10494: b"SPN100,FMI1"},
        )
        writer.write(bytes.fromhex(raw_hex))
        await writer.drain()

        # ACK oficial Teltonika: 4 bytes big-endian com número de registros recebidos (1)
        avl_ack = await asyncio.wait_for(reader.readexactly(4), timeout=3)
        assert struct.unpack(">I", avl_ack)[0] == 1

        writer.close()
        await writer.wait_closed()

        assert srv.total_packets == 1
        assert srv.total_records == 1
        assert srv.total_incidents == 1
        assert "352093081234567" in srv.active_trucks
        assert srv.active_trucks["352093081234567"]["severity"] == "CRITICO_PARADA"

        # Alerta instantâneo formatado e despachado
        assert len(dispatched_alerts) == 1
        alert_text, incident = dispatched_alerts[0]
        assert "PARAR EM SEGURANÇA AGORA" in alert_text
        assert "€" in alert_text
        assert "/api/reports/REP-FMC650-1/view" in alert_text
        assert incident["alert_dispatched"] is True

        # Laudo Pré-Oficina salvo e renderizável em HTML
        assert len(saved_reports) == 1
        html_out = render_report_html(saved_reports[0])
        assert "REP-FMC650-1" in html_out
        assert "352093081234567" in html_out
    finally:
        await srv.stop()


@pytest.mark.asyncio
async def test_tcp_oversized_packet_rejected_without_crashing_server():
    srv = TeltonikaTCPServer(host="127.0.0.1", port=0)
    port = await srv.start()
    try:
        reader, writer = await asyncio.open_connection("127.0.0.1", port)
        imei = b"352093089999999"
        writer.write(struct.pack(">H", len(imei)) + imei)
        await writer.drain()
        assert await asyncio.wait_for(reader.readexactly(1), timeout=3) == b"\x01"

        # Header declarando 10 MB (> 64KB MAX_AVL_PACKET_BYTES) -> servidor fecha conexão com segurança
        writer.write(struct.pack(">II", 0, 10_000_000))
        await writer.drain()
        eof = await asyncio.wait_for(reader.read(16), timeout=3)
        assert eof == b""
        assert srv.is_running is True
        writer.close()
        await writer.wait_closed()
    finally:
        await srv.stop()


def test_http_fmc650_status_and_pre_workshop_report_e2e():
    with TestClient(app) as client:
        r_status = client.get("/api/fleet/teltonika/fmc650/status")
        assert r_status.status_code == 200
        st = r_status.json()
        assert st["protocol"] == "Teltonika Codec 8 Extended (0x8E) TCP"
        assert "active_trucks" in st

        r_rep = client.post(
            "/api/fleet/teltonika/fmc650/pre-workshop-report",
            json={
                "imei": "352093081112223",
                "io_elements": {"10494": "SPN100,FMI1", "10428": 1, "115": 109},
                "truck_info": {"plate": "1234-KLM", "model": "Volvo FH500", "fleet_name": "TransLeón SL"},
            },
        )
        assert r_rep.status_code == 200
        data = r_rep.json()
        assert data["diagnosis"]["severity"] == "CRITICO_PARADA"
        assert "PARAR EM SEGURANÇA AGORA" in data["alert_message"]
        assert "1234-KLM" in data["alert_message"]
        view_url = data["pre_workshop_report"]["view_url"]

        # Confirma que o Laudo Pré-Oficina abre em HTML (200 OK)
        r_html = client.get(view_url)
        assert r_html.status_code == 200
        assert "1234-KLM" in r_html.text
        assert "Volvo FH500" in r_html.text
