#!/usr/bin/env python3
"""
flight_recorder_3min.py — Gravador de Caixa-Preta em Movimento (Stand-by Trigger + SQLite + JSONL)
Projeto AgentCarDiag

Funcionalidades:
  - Modo Stand-by Automático: aguarda o motor dar a partida (RPM > 100) antes de iniciar o cronômetro.
  - Parada Graciosa: encerra imediatamente se o arquivo 'stop_rec.flag' for criado ou ao atingir a duração.
  - Persistência Dupla: grava cada amostra com flush=True em arquivo .jsonl e na tabela obd_metrics do cardiag.db.
  - Suporta perfis cirúrgicos de 5 a 8 PIDs (Turbo/Diesel, Mistura/Rampa Estática P0171, GDI Rail, Transmissão DSG/PDK).
"""

from __future__ import annotations

import argparse
import asyncio
import json
import sqlite3
import time
from datetime import datetime, timezone
from pathlib import Path
from typing import Dict, List, Optional

from vlinker_diag import VLinkerBLE, parse_kwp_or_can_pid_bytes

BASE_DIR = Path(__file__).resolve().parent
DB_PATH = BASE_DIR / "server" / "data" / "cardiag.db"
STOP_FLAG = BASE_DIR / "stop_rec.flag"


def decode_pid(pid: str, b: List[int]) -> Optional[float]:
    if not b:
        return None
    p = pid.upper()
    if p == "010C" and len(b) >= 2:
        return round((b[0] * 256 + b[1]) / 4.0, 1)
    if p == "010D":
        return float(b[0])
    if p == "0104":
        return round(b[0] * 100.0 / 255.0, 1)
    if p in ("0105", "010F", "0146", "015C"):
        return float(b[0] - 40)
    if p in ("0106", "0107", "0108", "0109"):
        return round((b[0] - 128) * 100.0 / 128.0, 2)
    if p in ("010B", "0133", "0170"):
        return float(b[0])
    if p == "010E":
        return round((b[0] / 2.0) - 64.0, 1)
    if p == "0110" and len(b) >= 2:
        return round((b[0] * 256 + b[1]) / 100.0, 2)
    if p in ("0111", "0149", "014A"):
        return round(b[0] * 100.0 / 255.0, 1)
    if p == "0123" and len(b) >= 2:
        # Pressão Rail em bar ((A*256+B)*10 kPa / 100 = bar)
        return round(((b[0] * 256 + b[1]) * 10.0) / 100.0, 1)
    if p in ("0124", "0134", "0144") and len(b) >= 2:
        return round(((b[0] * 256 + b[1]) * 2.0) / 65536.0, 4)
    if p == "0142" and len(b) >= 2:
        return round((b[0] * 256 + b[1]) / 1000.0, 2)
    return float(b[0])


PROFILES: Dict[str, List[str]] = {
    "turbo_diesel": ["010C", "010D", "010B", "0133", "0110", "0123", "0149", "0105"],
    "fuel_trim_ramp": ["010C", "0110", "0106", "0107", "0134", "0104", "0105", "010E"],
    "gdi_rail": ["010C", "0123", "0106", "0107", "010B", "0111", "0149", "0105"],
    "dsg_pdk_slip_audit": ["010C", "010D", "010B", "0133", "0110", "0123", "0149", "014C"],
}


def detect_transient_markers(sample: Dict[str, object]) -> List[str]:
    """Detecta transientes críticos em tempo real para comutar taxa adaptativa e gravar marcadores."""
    markers: List[str] = []
    pedal = sample.get("0149")
    map_kpa = sample.get("010B")
    rpm = sample.get("010C")
    boost_rel = sample.get("boost_rel_bar")
    stft = sample.get("0106")
    rail = sample.get("0123")

    if isinstance(pedal, (int, float)) and float(pedal) >= 60.0:
        markers.append("PEDAL_TORQUE_MONITOR_ZONE_60PCT")
    if isinstance(map_kpa, (int, float)) and float(map_kpa) >= 255.0:
        markers.append("PID_010B_8BIT_255KPA_SATURATION")
    if isinstance(rpm, (int, float)) and float(rpm) > 2000 and isinstance(boost_rel, (int, float)) and float(boost_rel) <= 0.05:
        markers.append("UNDERBOOST_AT_LOAD")
    if isinstance(stft, (int, float)) and abs(float(stft)) >= 20.0:
        markers.append("FUEL_TRIM_SATURATION_20PCT")
    if isinstance(rail, (int, float)) and 0 < float(rail) < 12.0 and isinstance(rpm, (int, float)) and float(rpm) > 500:
        markers.append("GDI_LOW_RAIL_PRESSURE_COLLAPSE")
    return markers


def replay_flight_log(jsonl_path: str) -> List[Dict[str, object]]:
    """Recupera e executa replay determinístico de uma sessão gravada em .jsonl."""
    p = Path(jsonl_path)
    if not p.is_absolute():
        p = BASE_DIR / p
    if not p.exists():
        print(f"❌ Arquivo de replay não encontrado: {p}")
        return []
    samples: List[Dict[str, object]] = []
    markers_total = 0
    with open(p, "r", encoding="utf-8") as f:
        for line in f:
            s = line.strip()
            if not s:
                continue
            try:
                doc = json.loads(s)
                samples.append(doc)
                mks = doc.get("markers", [])
                if isinstance(mks, list) and mks:
                    markers_total += len(mks)
            except Exception:
                continue
    print(f"📼 [REPLAY] {len(samples)} amostras recuperadas de {p.name} ({markers_total} marcadores de evento).")
    for doc in samples:
        sno = doc.get("sample", 0)
        el = doc.get("elapsed_s", 0.0)
        mks = doc.get("markers", [])
        mk_tag = f" ⚠️ MARKERS={mks}" if mks else ""
        kv = " | ".join(
            f"{k}={v}"
            for k, v in doc.items()
            if k not in ("sample", "timestamp", "elapsed_s", "raw_hex", "markers", "polling_mode")
        )
        print(f"[#{int(sno):04d} | {float(el):6.1f}s] {kv}{mk_tag}")
    return samples


async def record_flight(
    profile: str = "turbo_diesel",
    duration_s: int = 180,
    output_jsonl: str = "flight_log.jsonl",
    protocol: str = "6",
    wait_start: bool = True,
    ring_capacity: int = 600,
) -> None:
    from collections import deque

    base_pids = PROFILES.get(profile, PROFILES["turbo_diesel"])
    fast_pids = [p for p in base_pids if p in ("010C", "010D", "010B", "0123", "0149", "0106")] or base_pids[:4]
    out_path = BASE_DIR / output_jsonl
    if STOP_FLAG.exists():
        STOP_FLAG.unlink()

    ring_buffer: deque = deque(maxlen=ring_capacity)

    conn: Optional[sqlite3.Connection] = None
    session_id = "flight_session"
    if DB_PATH.exists():
        try:
            conn = sqlite3.connect(str(DB_PATH))
            row = conn.execute("SELECT id FROM sessions WHERE is_active = 1 LIMIT 1").fetchone()
            if row:
                session_id = row[0]
        except Exception:
            conn = None

    async with VLinkerBLE(protocol=protocol) as vl:
        if protocol in ("0", "3", "4", "5"):
            ok, msg = await vl.ensure_kwp_init()
            print(f"🔌 K-Line Status: {msg}")
        else:
            await vl.set_can_target("7E0", "7E8")

        if wait_start:
            print("⏳ [STAND-BY] Aguardando partida do motor (RPM > 100)...")
            while not STOP_FLAG.exists():
                raw_rpm = await vl.cmd("010C", timeout=2.5)
                b_rpm = parse_kwp_or_can_pid_bytes(raw_rpm, "410C")
                rpm_val = decode_pid("010C", b_rpm) or 0.0
                if rpm_val > 100:
                    print(f"🚀 Motor em funcionamento ({rpm_val} RPM)! Iniciando gravação adaptativa de {duration_s}s...")
                    break
                await asyncio.sleep(0.5)

        t0 = time.time()
        sample_no = 0
        adaptive_fast_cycles = 0
        with open(out_path, "a", encoding="utf-8") as jf:
            while (time.time() - t0) < duration_s and not STOP_FLAG.exists():
                sample_no += 1
                now_iso = datetime.now(timezone.utc).isoformat()
                elapsed = round(time.time() - t0, 2)
                polling_mode = "FAST_TRANSIENT" if adaptive_fast_cycles > 0 else "NORMAL_ADAPTIVE"
                active_pids = fast_pids if adaptive_fast_cycles > 0 else base_pids
                if adaptive_fast_cycles > 0:
                    adaptive_fast_cycles -= 1

                sample: Dict[str, object] = {
                    "sample": sample_no,
                    "timestamp": now_iso,
                    "elapsed_s": elapsed,
                    "polling_mode": polling_mode,
                }
                raw_hex_map: Dict[str, str] = {}
                for pid in active_pids:
                    raw = await vl.cmd(pid, timeout=2.0)
                    raw_hex_map[pid] = raw.strip()
                    expected = "41" + pid[2:]
                    b_data = parse_kwp_or_can_pid_bytes(raw, expected)
                    val = decode_pid(pid, b_data)
                    sample[pid] = val
                    if conn and val is not None:
                        try:
                            conn.execute(
                                "INSERT INTO obd_metrics (session_id, timestamp, metric_name, metric_value, raw_response) VALUES (?, ?, ?, ?, ?)",
                                (session_id, now_iso, pid, float(val), raw),
                            )
                        except Exception:
                            pass

                # Cálculos derivados automáticos (Boost Relativo e Relação RPM/km/h)
                if sample.get("010B") is not None and sample.get("0133") is not None:
                    sample["boost_rel_bar"] = round((float(sample["010B"]) - float(sample["0133"])) / 100.0, 2)
                if sample.get("010C") and sample.get("010D") and float(sample["010D"]) > 1.0:
                    sample["rpm_per_kmh"] = round(float(sample["010C"]) / float(sample["010D"]), 2)

                markers = detect_transient_markers(sample)
                if markers:
                    adaptive_fast_cycles = 5  # Mantém aquisição rápida pelos próximos 5 ciclos após transiente
                sample["markers"] = markers
                sample["raw_hex"] = raw_hex_map
                ring_buffer.append(sample)

                if conn:
                    conn.commit()
                jf.write(json.dumps(sample, ensure_ascii=False) + "\n")
                jf.flush()
                print(
                    f"[#{sample_no:04d} | {elapsed:6.1f}s | {polling_mode}] "
                    + " | ".join(
                        f"{k}={v}"
                        for k, v in sample.items()
                        if k not in ("sample", "timestamp", "elapsed_s", "raw_hex", "markers", "polling_mode")
                    )
                )

    if conn:
        conn.close()
    print(f"✅ Gravação concluída ({sample_no} amostras salvas em {out_path}; buffer circular={len(ring_buffer)}).")


def main() -> None:
    parser = argparse.ArgumentParser(description="Gravador de Caixa-Preta Adaptativo AgentCarDiag")
    parser.add_argument("--profile", choices=list(PROFILES.keys()), default="turbo_diesel")
    parser.add_argument("--duration", type=int, default=180, help="Duração em segundos (default: 180)")
    parser.add_argument("--out", default="flight_log.jsonl", help="Arquivo JSONL de saída")
    parser.add_argument("--proto", default="6", help="Protocolo ATSP (6=CAN, 0=Auto/K-Line)")
    parser.add_argument("--no-wait", action="store_true", help="Inicia imediatamente sem aguardar RPM > 100")
    parser.add_argument("--replay", default=None, help="Executa recuperação e replay de um arquivo .jsonl existente")
    args = parser.parse_args()
    if args.replay:
        replay_flight_log(args.replay)
        return
    asyncio.run(
        record_flight(
            profile=args.profile,
            duration_s=args.duration,
            output_jsonl=args.out,
            protocol=args.proto,
            wait_start=not args.no_wait,
        )
    )


if __name__ == "__main__":
    main()
