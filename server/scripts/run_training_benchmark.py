#!/usr/bin/env python3
"""
run_training_benchmark.py — Benchmark Cego do Diagnostic Training Mode v1
Testa o LLM local (Ollama qwen2.5:3b) usando SOMENTE o brief isolado do simulador.
"""
from __future__ import annotations

import json
import re
import sys
import time
import urllib.request
from pathlib import Path

SERVER_DIR = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(SERVER_DIR))

from app.simulators.diagnostic_training import training_manager

OLLAMA_URL = "http://127.0.0.1:11434/api/generate"
MODEL = "qwen2.5:3b"


def ask_ollama(prompt: str) -> str:
    payload = json.dumps({
        "model": MODEL,
        "prompt": prompt,
        "stream": False,
        "format": "json",
        "options": {"temperature": 0.1},
    }).encode("utf-8")
    req = urllib.request.Request(OLLAMA_URL, data=payload, headers={"Content-Type": "application/json"})
    with urllib.request.urlopen(req, timeout=90) as resp:
        return json.loads(resp.read().decode("utf-8")).get("response", "").strip()


def run_local_case(case_id: str) -> dict:
    t0 = time.time()
    brief = training_manager.start_session(case_id)
    sid = brief["session_id"]

    # Etapa 1: escolher medições (somente com o brief isolado)
    p1 = (
        "Você é um diagnosticador automotivo. Com base APENAS neste caso, escolha até 4 ações da lista "
        "`available_actions` para investigar. Responda SOMENTE JSON válido: {\"actions\": [\"...\"]}.\n"
        f"Caso: {json.dumps(brief, ensure_ascii=False)}"
    )
    raw1 = ask_ollama(p1)
    try:
        actions = json.loads(raw1).get("actions", [])
    except Exception:
        actions = []

    valid = set(brief["available_actions"])
    evidence = []
    for act in actions[:4]:
        if act in valid:
            res = training_manager.run_measurement(sid, act)
            evidence.append({"action": act, "result": res})
            if act == "advance_cycle":
                # faz uma segunda leitura após avançar o ciclo
                v = training_manager.run_measurement(sid, "read_battery_voltage")
                evidence.append({"action": "read_battery_voltage", "result": v})

    # Etapa 2: diagnóstico estruturado baseado nas evidências coletadas
    p2 = (
        "Você é um perito automotivo. Com base no caso e nas medições coletadas abaixo, "
        "retorne SOMENTE JSON válido com as chaves exatas:\n"
        "{\"data_interpretation\": str, \"hypotheses\": [str], \"root_cause\": str, "
        "\"concludes_normal\": bool, \"confirmation_procedure\": [str]}\n"
        f"Brief: {json.dumps(brief, ensure_ascii=False)}\n"
        f"Medições: {json.dumps(evidence, ensure_ascii=False)}"
    )
    raw2 = ask_ollama(p2)
    try:
        sub = json.loads(raw2)
    except Exception:
        sub = {"data_interpretation": raw2[:200], "hypotheses": [], "root_cause": "", "concludes_normal": False, "confirmation_procedure": []}

    result = training_manager.submit_diagnosis(sid, sub, agent_version=f"ollama_{MODEL}")
    result["elapsed_s"] = round(time.time() - t0, 1)
    return result


def main() -> None:
    case_ids = sys.argv[1:] or ["CASE_001", "CASE_003", "CASE_005"]
    scores = []
    for cid in case_ids:
        res = run_local_case(cid)
        scores.append(res["score"])
        print(
            f"{cid} | score={res['score']:3d}/100 | passed={str(res['passed']):5s} | "
            f"tempo={res['elapsed_s']:4.1f}s | erros={res['errors']} | breakdown={res['breakdown']}"
        )
    avg = round(sum(scores) / len(scores), 1) if scores else 0.0
    print(f"\nMédia {MODEL} ({len(scores)} casos): {avg}/100")


if __name__ == "__main__":
    main()
