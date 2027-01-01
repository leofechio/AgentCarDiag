"""
teltonika_tcp_server.py — Receptor TCP Real Teltonika FMC650 (Codec 8 Extended)
+ Motor de Alerta Instantâneo (Telegram/Webhook) + Geração Automática de Laudo Pré-Oficina.

Protocolo Oficial Teltonika TCP:
  1. Tracker envia IMEI: [2B big-endian len][ASCII IMEI]
  2. Servidor valida IMEI e responde: b"\x01" (aceito) ou b"\x00" (rejeitado)
  3. Tracker envia pacote AVL Codec 8E: [4B 0x00000000][4B data_len][data_len bytes][4B CRC16]
  4. Servidor processa, avalia risco de motor e responde ACK: [4B big-endian num_records]
"""

from __future__ import annotations

import asyncio
import json
import logging
import os
import struct
import urllib.request
from collections import deque
from datetime import datetime, timezone
from typing import Any, Awaitable, Callable, Deque, Dict, List, Optional

from app import database as db
from app.core.fleet_degradation_engine import fleet_degradation_engine
from app.core.teltonika_fmc650 import evaluate_truck_telemetry, parse_codec8e_packet

logger = logging.getLogger("cardiag.teltonika.tcp")

MAX_AVL_PACKET_BYTES = 65536
SOCKET_READ_TIMEOUT_S = 60.0
MAX_RECENT_INCIDENTS = 200


def format_instant_alert(
    diagnosis: Dict[str, Any],
    imei: str,
    report_url: Optional[str] = None,
    public_base_url: Optional[str] = None,
) -> str:
    """Formata alerta operacional claro (PT/ES) com Etiqueta Vermelha, Laranja ou Amarela."""
    tag = diagnosis.get("operational_tag")
    sev = diagnosis.get("severity", "SAUDAVEL")
    truck = diagnosis.get("truck") or {}
    label = truck.get("plate") or truck.get("model") or f"IMEI {imei}"

    if tag == "VERMELHA" or sev == "CRITICO_PARADA":
        header = f"🔴 ETIQUETA VERMELHA (PARAR EM SEGURANÇA AGORA) — {label}"
    elif tag == "LARANJA":
        header = f"🟠 ETIQUETA LARANJA (IR DIRETO AO TALLER AUTORIZADO) — {label}"
    elif tag == "AMARELA" or sev == "PREVENTIVA":
        header = f"🟡 ETIQUETA AMARELA (TERMINAR TURNO E LEVAR AO TALLER) — {label}"
    else:
        header = f"🟢 ETIQUETA VERDE (OPERAÇÃO NORMAL) — {label}"

    alerts = diagnosis.get("alerts") or []
    alert_lines = [f"• [{a.get('code')}] {a.get('title')}" for a in alerts[:5]]
    damage = diagnosis.get("estimated_damage_prevented") or []
    driver_actions = diagnosis.get("driver_actions") or []
    workshop_actions = diagnosis.get("workshop_actions") or []

    parts = [
        header,
        f"Risco Motor: {diagnosis.get('engine_risk_score', 0)}/100 | Saúde: {diagnosis.get('health_score', 100)}/100",
    ]
    if alert_lines:
        parts.append("Alertas:\n" + "\n".join(alert_lines))
    if damage:
        parts.append("Dano evitado estimado: " + " | ".join(damage))
    if driver_actions:
        parts.append("Checklist Motorista (30s): " + driver_actions[0])
    if workshop_actions:
        parts.append("Ação Pré-Oficina: " + workshop_actions[0])
    if report_url:
        base = (public_base_url or os.getenv("PUBLIC_BASE_URL", "https://diag.anality.me")).rstrip("/")
        parts.append(f"Laudo Pré-Oficina (QR/PDF): {base}{report_url}")

    return "\n".join(parts)


async def generate_pre_workshop_report(
    diagnosis: Dict[str, Any],
    imei: str,
    save_fn: Optional[Callable[[Dict[str, Any]], Awaitable[Dict[str, Any]]]] = None,
) -> Dict[str, Any]:
    """Cria e persiste automaticamente um Laudo Pré-Oficina a partir da telemetria FMC650."""
    truck = diagnosis.get("truck") or {}
    dtcs = [
        {
            "code": a.get("code", "J1939"),
            "desc": f"{a.get('title', '')} — {a.get('detail', '')}".strip(" —"),
        }
        for a in (diagnosis.get("alerts") or [])
    ]
    live_data: Dict[str, Any] = {
        "Etiqueta Operacional": diagnosis.get("operational_tag_label") or diagnosis.get("severity", "SAUDAVEL"),
        "Decisão Operacional": diagnosis.get("operational_decision", ""),
        "Risco de Motor": f"{diagnosis.get('engine_risk_score', 0)}/100",
        "Luz MIL": diagnosis.get("mil_state", "OFF"),
        "Tracker IMEI": imei,
    }
    if diagnosis.get("coolant_temp_c") is not None:
        live_data["Temp. Arrefecimento"] = f"{diagnosis['coolant_temp_c']} °C"
    if diagnosis.get("adblue_level_pct") is not None:
        live_data["Nível AdBlue"] = f"{diagnosis['adblue_level_pct']} %"

    verdict_parts = [
        f"PRÉ-DIAGNÓSTICO REMOTO TELTONIKA FMC650 ({diagnosis.get('severity')})",
        "Ações para o Motorista:\n" + "\n".join(f"• {a}" for a in (diagnosis.get("driver_actions") or [])),
        "Ações Recomendadas para a Oficina:\n" + "\n".join(f"• {a}" for a in (diagnosis.get("workshop_actions") or [])),
    ]
    if diagnosis.get("estimated_damage_prevented"):
        verdict_parts.append(
            "Dano Grave Evitado Estimado: " + ", ".join(diagnosis["estimated_damage_prevented"])
        )

    report_dict = {
        "workshop_id": truck.get("workshop_id", "oficina-matriz"),
        "client_name": truck.get("fleet_name") or "Frota Logística (FMC650)",
        "vehicle_vin": truck.get("vin") or f"IMEI-{imei}",
        "vehicle_model": truck.get("model") or "Caminhão Europeu (J1939 FMS)",
        "plate": truck.get("plate") or f"TRUCK-{imei[-4:]}",
        "odometer_km": str(truck.get("odometer_km") or ""),
        "dtcs": dtcs,
        "live_data": live_data,
        "ai_verdict": "\n\n".join(verdict_parts),
        "notes": f"Laudo Pré-Oficina gerado automaticamente via Teltonika FMC650 (IMEI {imei}).",
    }

    persister = save_fn or db.save_inspection_report
    saved = await persister(report_dict)
    report_id = saved["id"]
    return {
        "report_id": report_id,
        "view_url": f"/api/reports/{report_id}/view",
        "json_url": f"/api/reports/{report_id}/json",
    }


def _send_telegram_sync(bot_token: str, chat_id: str, text: str) -> bool:
    url = f"https://api.telegram.org/bot{bot_token}/sendMessage"
    payload = json.dumps({"chat_id": chat_id, "text": text}).encode("utf-8")
    req = urllib.request.Request(
        url, data=payload, headers={"Content-Type": "application/json"}, method="POST"
    )
    with urllib.request.urlopen(req, timeout=6) as resp:
        return resp.status == 200


class TeltonikaTCPServer:
    """Servidor TCP assíncrono para recepção real de rastreadores Teltonika FMC650."""

    def __init__(
        self,
        host: str = "0.0.0.0",
        port: int = 5027,
        report_saver: Optional[Callable[[Dict[str, Any]], Awaitable[Dict[str, Any]]]] = None,
        alert_dispatcher: Optional[Callable[[str, Dict[str, Any]], Awaitable[bool]]] = None,
    ) -> None:
        self.host = host
        self.port = port
        self._report_saver = report_saver
        self._alert_dispatcher = alert_dispatcher
        self._server: Optional[asyncio.AbstractServer] = None
        self.bound_port: Optional[int] = None
        self.total_packets: int = 0
        self.total_records: int = 0
        self.total_incidents: int = 0
        self.active_trucks: Dict[str, Dict[str, Any]] = {}
        self.recent_incidents: Deque[Dict[str, Any]] = deque(maxlen=MAX_RECENT_INCIDENTS)

    @property
    def is_running(self) -> bool:
        return self._server is not None and self._server.is_serving()

    async def start(self) -> int:
        if self.is_running and self.bound_port is not None:
            return self.bound_port
        self._server = await asyncio.start_server(self._handle_client, self.host, self.port)
        sock = self._server.sockets[0]
        self.bound_port = int(sock.getsockname()[1])
        logger.info(f"Teltonika FMC650 TCP Server ativo em {self.host}:{self.bound_port}")
        return self.bound_port

    async def stop(self) -> None:
        if self._server is not None:
            self._server.close()
            await self._server.wait_closed()
            self._server = None
            logger.info("Teltonika FMC650 TCP Server encerrado.")

    async def _dispatch_alert(self, message: str, incident: Dict[str, Any]) -> bool:
        if self._alert_dispatcher is not None:
            return await self._alert_dispatcher(message, incident)
        bot_token = os.getenv("TELEGRAM_BOT_TOKEN", "").strip()
        chat_id = os.getenv("TELEGRAM_CHAT_ID", "").strip()
        if not (bot_token and chat_id):
            return False
        try:
            return await asyncio.to_thread(_send_telegram_sync, bot_token, chat_id, message)
        except Exception as exc:
            logger.warning(f"Falha ao enviar alerta Telegram FMC650: {exc}")
            return False

    async def process_avl_packet(self, imei: str, raw_packet: bytes | str, truck_info: Optional[Dict[str, Any]] = None) -> Dict[str, Any]:
        raw_hex = raw_packet.hex() if isinstance(raw_packet, (bytes, bytearray)) else raw_packet
        parsed = parse_codec8e_packet(raw_hex)
        self.total_packets += 1
        records = parsed.get("records") or []
        self.total_records += len(records)

        last_diag: Optional[Dict[str, Any]] = None
        created_incidents: List[Dict[str, Any]] = []

        for rec in records:
            info = dict(truck_info or {})
            info.setdefault("imei", imei)
            diag = evaluate_truck_telemetry(rec.get("io") or {}, truck_info=info)
            last_diag = diag

            now_iso = datetime.now(timezone.utc).isoformat()
            self.active_trucks[imei] = {
                "imei": imei,
                "last_seen": now_iso,
                "severity": diag["severity"],
                "health_score": diag["health_score"],
                "engine_risk_score": diag["engine_risk_score"],
                "alerts_count": len(diag["alerts"]),
                "gps": rec.get("gps"),
            }

            # Alimenta motor de degradação silenciosa (Sprint 2)
            io_map = rec.get("io") or {}
            trend_sample: Dict[str, Any] = {}
            if diag.get("coolant_temp_c") is not None:
                trend_sample["coolant_temp_c"] = diag["coolant_temp_c"]
            if 66 in io_map:
                try:
                    v_raw = float(io_map[66])
                    trend_sample["battery_voltage_v"] = round(v_raw / 1000.0, 2) if v_raw > 100 else v_raw
                except (ValueError, TypeError):
                    pass
            if trend_sample:
                fleet_degradation_engine.record_sample(imei, trend_sample, truck_info=info)

            if diag["severity"] in ("CRITICO_PARADA", "PREVENTIVA"):
                self.total_incidents += 1
                if diag["severity"] == "CRITICO_PARADA":
                    fleet_degradation_engine.record_critical_prevention(
                        truck_id=imei,
                        plate=str(info.get("plate") or imei),
                        detail=", ".join(a.get("code", "") for a in diag["alerts"][:3]),
                    )
                report_meta: Optional[Dict[str, Any]] = None
                try:
                    report_meta = await generate_pre_workshop_report(
                        diag, imei=imei, save_fn=self._report_saver
                    )
                except Exception as exc:
                    logger.error(f"Erro ao gerar Laudo Pré-Oficina automático (IMEI {imei}): {exc}")

                alert_msg = format_instant_alert(
                    diag,
                    imei=imei,
                    report_url=report_meta["view_url"] if report_meta else None,
                )
                incident = {
                    "timestamp": now_iso,
                    "imei": imei,
                    "severity": diag["severity"],
                    "engine_risk_score": diag["engine_risk_score"],
                    "alerts": diag["alerts"],
                    "estimated_damage_prevented": diag["estimated_damage_prevented"],
                    "pre_workshop_report": report_meta,
                    "alert_message": alert_msg,
                    "alert_dispatched": False,
                }
                incident["alert_dispatched"] = await self._dispatch_alert(alert_msg, incident)
                self.recent_incidents.appendleft(incident)
                created_incidents.append(incident)

        return {
            "num_records": len(records),
            "diagnosis": last_diag,
            "incidents": created_incidents,
        }

    async def _handle_client(self, reader: asyncio.StreamReader, writer: asyncio.StreamWriter) -> None:
        peer = writer.get_extra_info("peername")
        try:
            # 1. Handshake IMEI: [2B len][ASCII IMEI]
            len_bytes = await asyncio.wait_for(reader.readexactly(2), timeout=SOCKET_READ_TIMEOUT_S)
            imei_len = struct.unpack(">H", len_bytes)[0]
            if imei_len < 10 or imei_len > 20:
                writer.write(b"\x00")
                await writer.drain()
                return

            imei_raw = await asyncio.wait_for(reader.readexactly(imei_len), timeout=SOCKET_READ_TIMEOUT_S)
            imei = imei_raw.decode("ascii", errors="strict")
            if not imei.isdigit():
                writer.write(b"\x00")
                await writer.drain()
                return

            # Aceita IMEI
            writer.write(b"\x01")
            await writer.drain()

            # 2. Loop de recepção de pacotes Codec 8 Extended
            while True:
                try:
                    header = await asyncio.wait_for(reader.readexactly(8), timeout=SOCKET_READ_TIMEOUT_S)
                except asyncio.IncompleteReadError:
                    break

                preamble, data_len = struct.unpack(">II", header)
                if preamble != 0 or data_len == 0 or data_len > MAX_AVL_PACKET_BYTES:
                    logger.warning(f"Pacote FMC650 inválido de {peer} (IMEI {imei}): preamble={preamble}, len={data_len}")
                    break

                body_and_crc = await asyncio.wait_for(
                    reader.readexactly(data_len + 4), timeout=SOCKET_READ_TIMEOUT_S
                )
                raw_packet = header + body_and_crc

                try:
                    result = await self.process_avl_packet(imei, raw_packet)
                    ack = struct.pack(">I", result["num_records"])
                    writer.write(ack)
                    await writer.drain()
                except (ValueError, TypeError) as exc:
                    logger.warning(f"Erro ao decodificar pacote FMC650 (IMEI {imei}): {exc}")
                    break
        except (asyncio.TimeoutError, asyncio.IncompleteReadError, UnicodeDecodeError, ConnectionResetError):
            pass
        finally:
            try:
                writer.close()
                await writer.wait_closed()
            except Exception:
                pass

    def get_status(self) -> Dict[str, Any]:
        return {
            "running": self.is_running,
            "host": self.host,
            "port": self.bound_port or self.port,
            "protocol": "Teltonika Codec 8 Extended (0x8E) TCP",
            "total_packets": self.total_packets,
            "total_records": self.total_records,
            "total_incidents": self.total_incidents,
            "active_trucks_count": len(self.active_trucks),
            "active_trucks": list(self.active_trucks.values()),
            "recent_incidents": list(self.recent_incidents)[:20],
        }


teltonika_tcp_server = TeltonikaTCPServer(
    host=os.getenv("TELTONIKA_TCP_HOST", "0.0.0.0"),
    port=int(os.getenv("TELTONIKA_TCP_PORT", "5027")),
)
