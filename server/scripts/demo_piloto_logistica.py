#!/usr/bin/env python3
"""
demo_piloto_logistica.py — Demonstração Ao Vivo (1 Clique) para Transportadoras (Sprint 3)
Simula um caminhão europeu (ex.: Volvo FH500) enviando:
  1. Degradação silenciosa de arrefecimento (86 -> 87 -> 94 -> 98 °C) -> +8.500 € salvos no Dashboard
  2. Falha crítica real de pressão de óleo (SPN 100 FMI 1 + Luz Vermelha) -> Alerta + Laudo Pré-Oficina (HTML/QR)
"""

from __future__ import annotations

import argparse
import json
import urllib.request


def post_json(url: str, payload: dict) -> dict:
    data = json.dumps(payload).encode("utf-8")
    req = urllib.request.Request(
        url, data=data, headers={"Content-Type": "application/json"}, method="POST"
    )
    with urllib.request.urlopen(req, timeout=10) as resp:
        return json.loads(resp.read().decode("utf-8"))


def main() -> int:
    parser = argparse.ArgumentParser(description="Demo ao vivo AgentCarDiag FMC650 para transportadoras")
    parser.add_argument("--url", default="http://192.168.0.50:8000", help="URL base do servidor AgentCarDiag")
    parser.add_argument("--plate", default="1234-KLM", help="Matrícula do caminhão da demo")
    parser.add_argument("--model", default="Volvo FH500 Euro 6", help="Modelo do caminhão")
    parser.add_argument("--fleet", default="TransLeón Logística SL", help="Nome da transportadora")
    args = parser.parse_args()

    base = args.url.rstrip("/")
    truck_id = f"DEMO-{args.plate}"
    truck_info = {"plate": args.plate, "model": args.model, "fleet_name": args.fleet}

    print(f"=== DEMO AO VIVO AGENTCARDIAG — {args.fleet} ({args.plate} / {args.model}) ===\n")

    print("1) Simulando degradação silenciosa de arrefecimento (antes da luz vermelha de 105°C)...")
    last_trend = {}
    for temp in (86.0, 87.0, 94.5, 98.0):
        last_trend = post_json(
            f"{base}/api/fleet/teltonika/fmc650/trend-sample",
            {"truck_id": truck_id, "coolant_temp_c": temp, "truck_info": truck_info},
        )
    warnings = last_trend.get("silent_warnings") or []
    print(f"   -> Alertas silenciosos detectados: {len(warnings)} | Total salvo no painel: {last_trend.get('total_fleet_savings_eur', 0)} €")
    for w in warnings:
        print(f"   -> [{w['code']}] {w['evidence']} (+{w['estimated_savings_eur']} €)")

    print("\n2) Simulando falha crítica em rota (SPN 100 FMI 1 — Pressão de Óleo + Luz Vermelha)...")
    rep = post_json(
        f"{base}/api/fleet/teltonika/fmc650/pre-workshop-report",
        {
            "imei": "352093081234567",
            "io_elements": {"10494": "SPN100,FMI1", "10428": 1, "115": 108},
            "truck_info": truck_info,
        },
    )
    print("\n--- MENSAGEM INSTANTÂNEA PARA O CELULAR (TELEGRAM/WHATSAPP) ---")
    print(rep["alert_message"])
    print("---------------------------------------------------------------")
    print(f"\nLaudo Pré-Oficina (abrir no navegador): {base}{rep['pre_workshop_report']['view_url']}")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
