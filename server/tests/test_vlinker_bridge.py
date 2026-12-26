"""
test_vlinker_bridge.py — Suíte de Testes da Ponte Remota Mobile vLinker (Etapa 1)
Cobre os 13 cenários obrigatórios + equivalência de parsing/classificação/evidence_log
entre VLinkerBLE (local) e VLinkerRemoteWS (remoto via WebSocket).
"""

from __future__ import annotations

import asyncio
import json
import socket
import sys
import threading
import time
from pathlib import Path
from typing import Any, Dict, List, Optional
from unittest.mock import AsyncMock, MagicMock

import pytest
import uvicorn
import websockets
from starlette.testclient import TestClient

REPO_ROOT = Path(__file__).resolve().parents[2]
SERVER_DIR = REPO_ROOT / "server"
if str(REPO_ROOT) not in sys.path:
    sys.path.insert(0, str(REPO_ROOT))
if str(SERVER_DIR) not in sys.path:
    sys.path.insert(0, str(SERVER_DIR))

import vlinker_diag
from vlinker_diag import VLinkerBLE, VLinkerRemoteWS
from app.main import app
from app.routers.vlinker_bridge import bridge_manager


def _get_free_port() -> int:
    with socket.socket(socket.AF_INET, socket.SOCK_STREAM) as s:
        s.bind(("127.0.0.1", 0))
        return int(s.getsockname()[1])


class _LiveUvicornServer:
    """Sobe o FastAPI real em porta efêmera para testar websockets reais com VLinkerRemoteWS."""

    def __init__(self) -> None:
        self.port = _get_free_port()
        self.config = uvicorn.Config(app, host="127.0.0.1", port=self.port, log_level="warning")
        self.server = uvicorn.Server(self.config)
        self._thread: Optional[threading.Thread] = None

    def start(self) -> None:
        self._thread = threading.Thread(target=self.server.run, daemon=True)
        self._thread.start()
        deadline = time.time() + 5.0
        while time.time() < deadline:
            if self.server.started:
                return
            time.sleep(0.05)
        raise RuntimeError("Uvicorn de teste não iniciou a tempo.")

    def stop(self) -> None:
        self.server.should_exit = True
        if self._thread:
            self._thread.join(timeout=3.0)


class SimulatedPhoneBLEBridge:
    """
    Simula o futuro app Android Kotlin:
    - Recebe comandos via /ws/vlinker-phone
    - Processa chunks BLE fragmentados até '>' (mesmo se o WS cair após iniciar TX)
    - Suporta simulação de latência, desconexão durante comando e resposta atrasada.
    """

    def __init__(self, ws_url: str, responder: Any) -> None:
        self.ws_url = ws_url
        self.responder = responder
        self.ws: Any = None
        self.received_cmds: List[str] = []
        self.ble_completed_prompts: List[str] = []
        self._task: Optional[asyncio.Task] = None
        self._stop = False

    async def connect(self, ble_state: str = "ready", recovered: bool = False) -> None:
        self.ws = await websockets.connect(self.ws_url)
        ack = json.loads(await self.ws.recv())  # bridge_ack
        payload: Dict[str, Any] = {"type": "ble_status", "ble_state": ble_state, "recovered": recovered}
        if recovered and ack.get("recovery_nonce"):
            payload["recovery_nonce"] = ack["recovery_nonce"]
        await self.ws.send(json.dumps(payload))
        self._stop = False
        self._task = asyncio.create_task(self._loop())

    async def _loop(self) -> None:
        try:
            while not self._stop and self.ws is not None:
                raw = await self.ws.recv()
                msg = json.loads(raw)
                if msg.get("type") == "cmd":
                    req_id = msg["req_id"]
                    cmd_text = msg["cmd"]
                    self.received_cmds.append(cmd_text)
                    await self._handle_ble_tx_rx(req_id, cmd_text)
        except Exception:
            pass

    async def _handle_ble_tx_rx(self, req_id: str, cmd_text: str) -> None:
        chunks, delay_s, drop_ws_midway = self.responder(req_id, cmd_text)
        buf = bytearray()
        ws_dropped = False

        for idx, chunk in enumerate(chunks):
            if delay_s > 0:
                await asyncio.sleep(delay_s)
            if drop_ws_midway and not ws_dropped and idx == 0:
                ws_dropped = True
                if self.ws is not None:
                    await self.ws.close()
                    self.ws = None
            buf.extend(chunk.encode("ascii"))

        # Mesmo com WS caído, o celular concluiu o BLE até '>'
        if b">" in buf:
            self.ble_completed_prompts.append(req_id)

        if self.ws is not None:
            await self.ws.send(
                json.dumps(
                    {
                        "type": "cmd_result",
                        "req_id": req_id,
                        "raw": buf.decode("ascii", errors="ignore"),
                        "ble_ms": 15.0,
                        "error": None,
                        "ble_idle": True,
                    }
                )
            )

    async def close(self) -> None:
        self._stop = True
        if self.ws is not None:
            try:
                await self.ws.close()
            except Exception:
                pass
            self.ws = None
        if self._task:
            self._task.cancel()
            try:
                await self._task
            except BaseException:
                pass


@pytest.fixture(autouse=True)
def _clean_bridge_state():
    bridge_manager.reset_all()
    yield
    bridge_manager.reset_all()


@pytest.fixture(scope="module")
def live_server():
    srv = _LiveUvicornServer()
    srv.start()
    yield srv
    srv.stop()


# ---------------------------------------------------------------------------
# 1 a 6: ATZ, ATRV, Fragmentação, Prompt Separado, BUFFER FULL, NO DATA
# ---------------------------------------------------------------------------
@pytest.mark.asyncio
async def test_remote_ws_commands_fragmentation_and_errors(live_server: _LiveUvicornServer):
    def responder(_req_id: str, cmd: str):
        if cmd == "ATZ":
            return (["ELM327 v2.2\r\r>"], 0.0, False)
        if cmd == "ATRV":
            # Cenário 4: resposta e prompt '>' em notificações BLE separadas
            return (["12.7V\r\r", ">"], 0.01, False)
        if cmd == "01 00":
            # Cenário 3: resposta BLE fragmentada em múltiplos chunks
            return (["41 00 ", "BE 3F ", "A8 13\r", "\r>"], 0.005, False)
        if cmd == "ATMA":
            return (["BUFFER FULL\r\r>"], 0.0, False)
        if cmd == "01 99":
            return (["NO DATA\r\r>"], 0.0, False)
        return (["OK\r\r>"], 0.0, False)

    phone = SimulatedPhoneBLEBridge(
        f"ws://127.0.0.1:{live_server.port}/ws/vlinker-phone?device_id=dev-ok&session_id=sess-1",
        responder,
    )
    await phone.connect()
    try:
        async with VLinkerRemoteWS(
            bridge_url=f"ws://127.0.0.1:{live_server.port}/ws/vlinker-internal",
            device_id="dev-ok",
            session_id="sess-1",
            timeout_margin_s=1.0,
        ) as vl:
            r_atrv = await vl.cmd("ATRV", context="Tensão")
            r_0100 = await vl.cmd("01 00", context="PIDs suportados")
            r_buf = await vl.cmd("ATMA", context="Teste BUFFER FULL")
            r_nodata = await vl.cmd("01 99", context="Teste NO DATA")

            assert r_atrv == "12.7V"
            assert r_0100 == "41 00 BE 3F A8 13"
            assert r_buf == "BUFFER FULL"
            assert r_nodata == "NO DATA"

            verdicts = {rec["command_sent"]: rec["result"] for rec in vl.evidence_log}
            assert verdicts["ATZ"] == "POSITIVE_RESPONSE"
            assert verdicts["ATRV"] == "POSITIVE_RESPONSE"
            assert verdicts["01 00"] == "POSITIVE_RESPONSE"
            assert verdicts["ATMA"] == "ERROR_BUFFER_FULL"
            assert verdicts["01 99"] == "NO_DATA"
    finally:
        await phone.close()


# ---------------------------------------------------------------------------
# 7: Timeout por deadline absoluto
# ---------------------------------------------------------------------------
@pytest.mark.asyncio
async def test_remote_ws_absolute_timeout(live_server: _LiveUvicornServer):
    def responder(_req_id: str, cmd: str):
        if cmd == "01 0C":
            return (["41 0C 0F A0\r\r>"], 0.8, False)
        return (["OK\r\r>"], 0.0, False)

    phone = SimulatedPhoneBLEBridge(
        f"ws://127.0.0.1:{live_server.port}/ws/vlinker-phone?device_id=dev-to&session_id=sess-to",
        responder,
    )
    await phone.connect()
    try:
        async with VLinkerRemoteWS(
            bridge_url=f"ws://127.0.0.1:{live_server.port}/ws/vlinker-internal",
            device_id="dev-to",
            session_id="sess-to",
            timeout_margin_s=0.0,
        ) as vl:
            # timeout=0.25s -> effective_timeout=0.5s < 0.8s simulados
            resp = await vl.cmd("01 0C", timeout=0.25, context="Timeout esperado")
            assert resp == ""
            assert vl.evidence_log[-1]["result"] == "TIMEOUT"
    finally:
        await phone.close()


# ---------------------------------------------------------------------------
# 8 e 9: Desconexão durante comando + Reconexão sem repetição
# ---------------------------------------------------------------------------
@pytest.mark.asyncio
async def test_disconnect_mid_command_no_retry_and_recovery(live_server: _LiveUvicornServer):
    def responder(_req_id: str, cmd: str):
        if cmd == "22 F1 90":
            # Simula queda do WS após enviar ao BLE, mas BLE conclui até '>'
            return (["62 F1 90 ", "57 42 41\r\r>"], 0.08, True)
        return (["OK\r\r>"], 0.0, False)

    phone_url = f"ws://127.0.0.1:{live_server.port}/ws/vlinker-phone?device_id=dev-drop&session_id=sess-drop"
    phone = SimulatedPhoneBLEBridge(phone_url, responder)
    await phone.connect()
    try:
        async with VLinkerRemoteWS(
            bridge_url=f"ws://127.0.0.1:{live_server.port}/ws/vlinker-internal",
            device_id="dev-drop",
            session_id="sess-drop",
            timeout_margin_s=1.0,
        ) as vl:
            r_vin = await vl.cmd("22 F1 90", context="Comando com queda WS")
            assert r_vin == ""
            assert vl.evidence_log[-1]["result"] == "UNCERTAIN_RESULT"

            # Aguarda celular finalizar BLE localmente mesmo com WS caído
            await asyncio.sleep(0.25)
            assert len(phone.ble_completed_prompts) >= 1

            # Enquanto celular não reconectar e confirmar recuperação, não libera novo comando
            r_blocked = await vl.cmd("ATRV", context="Bloqueado aguardando recuperação")
            assert vl.evidence_log[-1]["result"] in ("PHONE_OFFLINE", "ADAPTER_NEEDS_RECOVERY")

            # Reconecta celular confirmando BLE idle/recuperado; comando 22 F1 90 NÃO deve ser repetido
            count_before = phone.received_cmds.count("22 F1 90")
            await phone.connect(ble_state="idle", recovered=True)
            r_ok = await vl.cmd("ATRV", context="Pós-recuperação")
            assert r_ok == "OK"
            assert phone.received_cmds.count("22 F1 90") == count_before
    finally:
        await phone.close()


# ---------------------------------------------------------------------------
# 10 e 11: Dois clientes no mesmo adaptador + Respostas atrasadas descartadas
# ---------------------------------------------------------------------------
def test_two_clients_same_adapter_and_late_response_discarded():
    client = TestClient(app)

    # Celular conecta e marca BLE pronto
    with client.websocket_connect("/ws/vlinker-phone?device_id=dev-shared&session_id=s1") as phone_ws:
        phone_ws.receive_json()  # bridge_ack
        phone_ws.send_json({"type": "ble_status", "ble_state": "ready"})

        with client.websocket_connect("/ws/vlinker-internal?device_id=dev-shared&session_id=s1") as int1:
            hello1 = int1.receive_json()
            assert hello1["type"] == "bridge_ready"

            # Segundo cliente interno no mesmo adaptador deve ser rejeitado (ADAPTER_BUSY)
            with client.websocket_connect("/ws/vlinker-internal?device_id=dev-shared&session_id=s1") as int2:
                err = int2.receive_json()
                assert err["type"] == "error"
                assert err["error"] == "ADAPTER_BUSY"

            # Teste de resposta atrasada + req_id duplicado:
            # 1) Envia cmd-1 com timeout curto (expira)
            int1.send_json({"type": "cmd", "req_id": "req-late-1", "cmd": "01 00", "timeout_ms": 200})
            _ = phone_ws.receive_json()
            res1 = int1.receive_json()
            assert res1["req_id"] == "req-late-1"
            assert res1["error"] == "TIMEOUT"

            # 2) Rejeição de req_id duplicado
            int1.send_json({"type": "cmd", "req_id": "req-late-1", "cmd": "01 00", "timeout_ms": 1000})
            dup_res = int1.receive_json()
            assert dup_res["error"] == "DUPLICATE_REQ_ID"

            # 3) Após timeout, adaptador exige confirmação de recuperação antes de aceitar novo comando
            int1.send_json({"type": "cmd", "req_id": "req-blocked-2", "cmd": "ATRV", "timeout_ms": 1000})
            blocked_res = int1.receive_json()
            assert blocked_res["error"] == "ADAPTER_NEEDS_RECOVERY"

            # Celular confirma que o barramento BLE está livre usando o recovery_nonce
            nonce = bridge_manager.get_or_create("dev-shared").recovery_nonce
            assert nonce is not None
            phone_ws.send_json({"type": "ble_status", "ble_state": "idle", "recovered": True, "recovery_nonce": nonce})

            # 4) Celular manda resposta atrasada de req-late-1 enquanto req-new-3 está ativo
            int1.send_json({"type": "cmd", "req_id": "req-new-3", "cmd": "ATRV", "timeout_ms": 1500})
            _ = phone_ws.receive_json()
            phone_ws.send_json({"type": "cmd_result", "req_id": "req-late-1", "raw": "41 00 FF\r\r>"})
            phone_ws.send_json({"type": "cmd_result", "req_id": "req-new-3", "raw": "12.5V\r\r>"})
            res2 = int1.receive_json()
            assert res2["req_id"] == "req-new-3"
            assert res2["raw"] == "12.5V\r\r>"
            assert bridge_manager.get_or_create("dev-shared").late_responses_discarded == 1


# ---------------------------------------------------------------------------
# 12 e 13: Autenticação inválida + Isolamento entre sessões/dispositivos
# ---------------------------------------------------------------------------
def test_invalid_auth_and_session_device_isolation():
    client = TestClient(app)

    # 12. Conexão simulando proxy externo sem token deve ser rejeitada (1008)
    with pytest.raises(Exception):
        with client.websocket_connect(
            "/ws/vlinker-phone?device_id=dev-sec",
            headers={"x-forwarded-for": "203.0.113.10"},
        ):
            pass

    with pytest.raises(Exception):
        with client.websocket_connect(
            "/ws/vlinker-internal?device_id=dev-sec",
            headers={"x-forwarded-for": "203.0.113.10"},
        ):
            pass

    # 13. Isolamento entre sessões no mesmo adaptador e isolamento entre device_ids distintos
    with client.websocket_connect("/ws/vlinker-phone?device_id=dev-A&session_id=sess-A") as p_a:
        p_a.receive_json()
        p_a.send_json({"type": "ble_status", "ble_state": "ready"})

        # Outra sessão tentando usar dev-A deve falhar
        with client.websocket_connect("/ws/vlinker-internal?device_id=dev-A&session_id=sess-B") as i_bad:
            err = i_bad.receive_json()
            assert err["type"] == "error"
            assert err["error"] == "SESSION_ISOLATION_VIOLATION"

        # Outro device_id (dev-B) com sess-B funciona isolado em paralelo
        with client.websocket_connect("/ws/vlinker-phone?device_id=dev-B&session_id=sess-B") as p_b:
            p_b.receive_json()
            p_b.send_json({"type": "ble_status", "ble_state": "ready"})
            with client.websocket_connect("/ws/vlinker-internal?device_id=dev-B&session_id=sess-B") as i_b:
                ready_b = i_b.receive_json()
                assert ready_b["type"] == "bridge_ready"
                assert ready_b["device_id"] == "dev-B"
                assert ready_b["session_id"] == "sess-B"


# ---------------------------------------------------------------------------
# Equivalência de parsing, classificação e evidence_logs (VLinkerBLE vs VLinkerRemoteWS)
# ---------------------------------------------------------------------------
@pytest.mark.asyncio
async def test_evidence_log_equivalence_local_vs_remote(live_server: _LiveUvicornServer, tmp_path: Path, monkeypatch):
    monkeypatch.setattr(vlinker_diag, "EVIDENCE_DIR", tmp_path)

    # 1) Local VLinkerBLE com BleakClient mockado
    vl_local = VLinkerBLE(protocol="6")
    mock_client = MagicMock()

    async def fake_write(_uuid, data: bytes, response: bool = False):
        cmd = data.decode("ascii").strip()
        reply_map = {
            "ATZ": b"ELM327 v2.2\r\r>",
            "ATE0": b"OK\r\r>",
            "ATL0": b"OK\r\r>",
            "ATS1": b"OK\r\r>",
            "ATH1": b"OK\r\r>",
            "ATAL": b"OK\r\r>",
            "ATSP6": b"OK\r\r>",
            "ATRV": b"12.6V\r\r>",
            "01 99": b"NO DATA\r\r>",
            "ATAR": b"OK\r\r>",
            "ATSH 7DF": b"OK\r\r>",
        }
        payload = reply_map.get(cmd, b"OK\r\r>")
        vl_local._on_notify(None, bytearray(payload))

    mock_client.__aenter__ = AsyncMock(return_value=mock_client)
    mock_client.__aexit__ = AsyncMock(return_value=None)
    mock_client.start_notify = AsyncMock()
    mock_client.write_gatt_char = AsyncMock(side_effect=fake_write)

    monkeypatch.setattr(vlinker_diag, "BleakClient", lambda *a, **kw: mock_client)

    async with vl_local as vl:
        await vl.cmd("ATRV", context="Tensão")
        await vl.cmd("01 99", context="Sem dados")
        local_path = vl.save_evidence_report("local_eq")

    # 2) Remoto VLinkerRemoteWS contra celular simulado com as mesmas respostas
    def responder(_req_id: str, cmd: str):
        reply_map = {
            "ATZ": "ELM327 v2.2\r\r>",
            "ATRV": "12.6V\r\r>",
            "01 99": "NO DATA\r\r>",
        }
        return ([reply_map.get(cmd, "OK\r\r>")], 0.0, False)

    phone = SimulatedPhoneBLEBridge(
        f"ws://127.0.0.1:{live_server.port}/ws/vlinker-phone?device_id=dev-eq&session_id=sess-eq",
        responder,
    )
    await phone.connect()
    try:
        async with VLinkerRemoteWS(
            protocol="6",
            bridge_url=f"ws://127.0.0.1:{live_server.port}/ws/vlinker-internal",
            device_id="dev-eq",
            session_id="sess-eq",
            timeout_margin_s=1.0,
        ) as vl_rem:
            await vl_rem.cmd("ATRV", context="Tensão")
            await vl_rem.cmd("01 99", context="Sem dados")
            remote_path = vl_rem.save_evidence_report("remote_eq")
    finally:
        await phone.close()

    local_json = json.loads(local_path.read_text(encoding="utf-8"))
    remote_json = json.loads(remote_path.read_text(encoding="utf-8"))

    assert set(local_json.keys()) == set(remote_json.keys())
    assert local_json["total_commands"] == remote_json["total_commands"]

    for rec_l, rec_r in zip(local_json["evidence_records"], remote_json["evidence_records"]):
        assert set(rec_l.keys()) == set(rec_r.keys())
        assert rec_l["command_sent"] == rec_r["command_sent"]
        assert rec_l["response_received"] == rec_r["response_received"]
        assert rec_l["result"] == rec_r["result"]
        assert rec_l["protocol_code"] == rec_r["protocol_code"]
        assert rec_l["tx_header"] == rec_r["tx_header"]


# ---------------------------------------------------------------------------
# Etapa 1.1: Tokens específicos vs legado, /status protegido, limites, recovery_nonce e single-worker
# ---------------------------------------------------------------------------
def test_specific_tokens_isolate_from_ws_token(monkeypatch):
    from app.config import WS_TOKEN

    client = TestClient(app)
    monkeypatch.setenv("VLINKER_PHONE_TOKEN", "phone-secret-123")
    monkeypatch.setenv("VLINKER_INTERNAL_TOKEN", "internal-secret-456")

    # WS_TOKEN legado NÃO deve contornar tokens específicos configurados
    with pytest.raises(Exception):
        with client.websocket_connect(
            f"/ws/vlinker-phone?device_id=dev-tok&token={WS_TOKEN}",
            headers={"x-forwarded-for": "203.0.113.5"},
        ):
            pass

    with pytest.raises(Exception):
        with client.websocket_connect(f"/ws/vlinker-internal?device_id=dev-tok&token={WS_TOKEN}"):
            pass

    # Token do celular não abre endpoint interno e vice-versa
    with pytest.raises(Exception):
        with client.websocket_connect("/ws/vlinker-internal?device_id=dev-tok&token=phone-secret-123"):
            pass

    with pytest.raises(Exception):
        with client.websocket_connect(
            "/ws/vlinker-phone?device_id=dev-tok&token=internal-secret-456",
            headers={"x-forwarded-for": "203.0.113.5"},
        ):
            pass

    # Tokens específicos válidos funcionam
    with client.websocket_connect(
        "/ws/vlinker-phone?device_id=dev-tok&token=phone-secret-123",
        headers={"x-forwarded-for": "203.0.113.5"},
    ) as p_ws:
        ack = p_ws.receive_json()
        assert ack["type"] == "bridge_ack"
        with client.websocket_connect("/ws/vlinker-internal?device_id=dev-tok&token=internal-secret-456") as i_ws:
            ready = i_ws.receive_json()
            assert ready["type"] == "bridge_ready"


def test_legacy_ws_token_when_specific_unset(monkeypatch):
    from app.config import WS_TOKEN

    monkeypatch.delenv("VLINKER_PHONE_TOKEN", raising=False)
    monkeypatch.delenv("VLINKER_INTERNAL_TOKEN", raising=False)
    client = TestClient(app)

    with client.websocket_connect(
        f"/ws/vlinker-phone?device_id=dev-leg&token={WS_TOKEN}",
        headers={"x-forwarded-for": "203.0.113.5"},
    ) as p_ws:
        assert p_ws.receive_json()["type"] == "bridge_ack"


def test_status_endpoint_requires_authentication():
    from app.config import ADMIN_USER, ADMIN_PASSWORD

    client = TestClient(app)
    r_unauth = client.get("/api/vlinker-bridge/status")
    assert r_unauth.status_code == 401

    r_auth = client.get("/api/vlinker-bridge/status", auth=(ADMIN_USER, ADMIN_PASSWORD))
    assert r_auth.status_code == 200
    assert "adapters" in r_auth.json()


def test_input_validation_oversized_ws_and_spoofed_recovery():
    from app.routers.vlinker_bridge import (
        MAX_WS_BRIDGE_BYTES,
        MAX_TRACKED_REQ_IDS,
        validate_single_worker_mode,
        _bounded_add,
    )
    from collections import OrderedDict

    client = TestClient(app)

    # Identificadores inválidos são rejeitados com fechamento 1008
    with pytest.raises(Exception):
        with client.websocket_connect("/ws/vlinker-phone?device_id=bad/device!id"):
            pass
    with pytest.raises(Exception):
        with client.websocket_connect("/ws/vlinker-internal?device_id=dev1&session_id=bad$sess"):
            pass

    # Payload WS excessivamente grande é rejeitado com PAYLOAD_TOO_LARGE
    with client.websocket_connect("/ws/vlinker-phone?device_id=dev-big") as p_ws:
        p_ws.receive_json()
        p_ws.send_text("A" * (MAX_WS_BRIDGE_BYTES + 100))
        err = p_ws.receive_json()
        assert err["error"] == "PAYLOAD_TOO_LARGE"

    # Recuperação falsificada (ble_state='idle' sem recovery_nonce) NÃO limpa needs_recovery
    st = bridge_manager.get_or_create("dev-rec")
    st.trigger_recovery("req-lost-1")
    assert st.needs_recovery is True
    assert st.clear_recovery_if_valid({"ble_state": "idle", "recovered": True}) is False
    assert st.needs_recovery is True
    assert st.clear_recovery_if_valid({"ble_state": "idle", "recovery_nonce": st.recovery_nonce}) is True
    assert st.needs_recovery is False

    # Limite de crescimento de seen_req_ids
    od: OrderedDict = OrderedDict()
    for i in range(MAX_TRACKED_REQ_IDS + 50):
        _bounded_add(od, f"req-{i}", MAX_TRACKED_REQ_IDS)
    assert len(od) == MAX_TRACKED_REQ_IDS

    # Guarda single-worker
    import os
    old_val = os.environ.get("WEB_CONCURRENCY")
    try:
        os.environ["WEB_CONCURRENCY"] = "4"
        with pytest.raises(RuntimeError):
            validate_single_worker_mode()
    finally:
        if old_val is None:
            os.environ.pop("WEB_CONCURRENCY", None)
        else:
            os.environ["WEB_CONCURRENCY"] = old_val

