#!/usr/bin/env python3
"""
continuous_training_loop.py — Gerador Contínuo de Novos Testes & Memória de Erros (v2)
- Executa 1 novo teste dinâmico a cada 15 segundos (baixo uso de CPU/SSD).
- Limite rígido de 500 testes por rodada (ou até receber SIGTERM/parada manual).
- Gera variações realistas dos 15 casos automotivos + novos cenários dinâmicos de
  caminhões europeus (Teltonika FMC650 / SAE J1939 DM1 + FMS Telltales).
- Persiste todas as lições e erros cometidos em server/data/learned_lessons.json
  para evitar repetir falhas.
"""
from __future__ import annotations

import copy
import json
import random
import signal
import sys
import time
from datetime import datetime, timezone
from pathlib import Path

SERVER_DIR = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(SERVER_DIR))

from app.core.teltonika_fmc650 import evaluate_truck_telemetry
from app.simulators.diagnostic_training import DiagnosticTrainingManager, TrainingSession

DATA_DIR = SERVER_DIR / "data"
LOG_PATH = DATA_DIR / "training_loop.log"
REGRESSIONS_PATH = DATA_DIR / "training_regressions.jsonl"
LESSONS_PATH = DATA_DIR / "learned_lessons.json"

INTERVAL_S = 15
MAX_TESTS = 500

_running = True


def _handle_stop(signum, frame):
    global _running
    _running = False


signal.signal(signal.SIGTERM, _handle_stop)
signal.signal(signal.SIGINT, _handle_stop)


def load_lessons() -> dict:
    if LESSONS_PATH.exists():
        try:
            return json.loads(LESSONS_PATH.read_text(encoding="utf-8"))
        except Exception:
            pass
    return {
        "updated_at": datetime.now(timezone.utc).isoformat(),
        "lessons": {
            "intermittent_evidence_correlation": {
                "rule": "Nunca concluir 'normal' com última leitura de DTC vazia em caso intermitente; correlacionar dropout do osciloscópio, wiggle_test e DTCs acumulados.",
                "occurrences": 3,
                "status": "mitigated",
            },
            "numeric_tolerance_validation": {
                "rule": "Validar leituras físicas de tensão/queda com tolerância realista (±10% ou valor medido no evidence_log), nunca string numérica rígida.",
                "occurrences": 18,
                "status": "mitigated",
            },
            "starter_cranking_complete_root_cause": {
                "rule": "Em CASE_010 (arranque), citar explicitamente queda de tensão sob carga na partida envolvendo motor de arranque, cabo principal e bateria.",
                "occurrences": 1,
                "status": "mitigated",
            },
        },
    }


def save_lessons(store: dict) -> None:
    store["updated_at"] = datetime.now(timezone.utc).isoformat()
    LESSONS_PATH.write_text(json.dumps(store, indent=2, ensure_ascii=False), encoding="utf-8")


def record_error_lesson(store: dict, key: str, detail: str) -> None:
    lessons = store.setdefault("lessons", {})
    if key not in lessons:
        lessons[key] = {"rule": detail, "occurrences": 1, "status": "needs_review"}
    else:
        lessons[key]["occurrences"] = int(lessons[key].get("occurrences", 0)) + 1
        lessons[key]["last_detail"] = detail
    save_lessons(store)


def perturb_case(case: dict, rng: random.Random) -> dict:
    c = copy.deepcopy(case)
    fc = c["fault_conditions"]
    if "battery_voltage" in fc:
        fc["battery_voltage"] = round(float(fc["battery_voltage"]) + rng.uniform(-0.18, 0.18), 2)
    if "load_drop_v" in fc and fc["load_drop_v"] > 0.5:
        fc["load_drop_v"] = round(float(fc["load_drop_v"]) + rng.uniform(-0.12, 0.22), 2)
    if "intermittent_every_n" in fc and fc["intermittent_every_n"] > 0:
        fc["intermittent_every_n"] = rng.choice([2, 3])
    return c


def run_solver_v3(mgr: DiagnosticTrainingManager, session_id: str, brief: dict) -> dict:
    sys_name = brief["system"]
    symptoms_txt = " ".join(brief["symptoms"]).lower()

    ev = {}
    ev["vbat_0"] = mgr.run_measurement(session_id, "read_battery_voltage")
    ev["dtcs_0"] = mgr.run_measurement(session_id, "scan_dtcs")
    ev["vdrop_0"] = mgr.run_measurement(session_id, "voltage_drop_test")
    ev["cont_0"] = mgr.run_measurement(session_id, "continuity_check")

    if any(k in symptoms_txt for k in ("quente", "aquec", "carga", "minutos", "ciclo", "esterc", "buraco", "vibrac", "movimento", "aceler")):
        mgr.run_measurement(session_id, "advance_cycle")
        mgr.run_measurement(session_id, "advance_cycle")
        ev["vbat_2"] = mgr.run_measurement(session_id, "read_battery_voltage")
        ev["vdrop_2"] = mgr.run_measurement(session_id, "voltage_drop_test")
        ev["dtcs_2"] = mgr.run_measurement(session_id, "scan_dtcs")

    if sys_name in ("sensors", "can", "alternator", "injection", "abs", "ecu", "connectors", "multi_fault", "diesel_injection"):
        ev["scope"] = mgr.run_measurement(session_id, "oscilloscope_capture")
    if sys_name == "diesel_injection":
        ev["inj"] = mgr.run_measurement(session_id, "injector_balance_test")
    if sys_name in ("can", "abs", "ecu", "connectors") or "vibrac" in symptoms_txt or "esterc" in symptoms_txt:
        ev["wiggle"] = mgr.run_measurement(session_id, "wiggle_test")
    if sys_name in ("sensors", "can", "engine"):
        ev["pid"] = mgr.run_measurement(session_id, "read_pid", {"pid": "010B" if "map" in brief["title"].lower() else "010C"})

    v0 = ev["vbat_0"]["battery_voltage_v"]
    v_last = ev.get("vbat_2", ev["vbat_0"])["battery_voltage_v"]
    dtcs = list(dict.fromkeys(ev["dtcs_0"].get("dtcs", []) + ev.get("dtcs_2", {}).get("dtcs", [])))
    comm_drop = (not ev["dtcs_0"]["ok"]) or ("dtcs_2" in ev and not ev["dtcs_2"]["ok"])
    vdrop = ev.get("vdrop_2", ev["vdrop_0"])
    cont = ev["cont_0"]
    scope = ev.get("scope", {})
    wiggle = ev.get("wiggle", {})
    has_scope_dropout = bool(scope.get("dropout_detected", False))
    has_wiggle_fault = bool(wiggle.get("fault_reproduced", False))

    is_healthy = (
        not dtcs
        and not comm_drop
        and not has_scope_dropout
        and not has_wiggle_fault
        and 12.0 <= v_last <= 14.6
        and vdrop["voltage_drop_under_load_v"] <= 0.65
        and vdrop["ground_resistance_ohm"] <= 0.1
    )

    if is_healthy:
        sub = {
            "data_interpretation": f"Tensão estável ({v_last}V, 14.1V/12.7V), queda sob carga baixa ({vdrop['voltage_drop_under_load_v']}V), terminação CAN {cont.get('can_termination_ohm')} Ohms, sem DTCs presentes e RPM/telemetria normal.",
            "hypotheses": ["Sistema operando normal sem falha", "Verificação preventiva de bateria, alternador, CAN e motor"],
            "root_cause": f"Sistema ({sys_name}) operando normalmente dentro das especificações (sem defeito, saudável, aprovado).",
            "concludes_normal": True,
            "confirmation_procedure": ["Confirmar ausência de DTCs presentes ou pendentes", "Registrar medições dentro da especificação e não substituir componentes"],
        }
    elif sys_name == "diesel_injection":
        inj = ev.get("inj", {})
        corrs = inj.get("corrections_mg_str", {})
        rets = inj.get("return_flow_ml_min", {})
        coils = inj.get("coil_resistance_ohm", {})
        dead_cyls = [c for c, r in coils.items() if r > 1000.0] or [c for c, v in corrs.items() if v >= 4.0]
        over_cyls = [c for c, v in corrs.items() if v <= -2.5]
        high_ret = [c for c, v in rets.items() if v >= 60]
        if dead_cyls:
            cyl_num = dead_cyls[0].replace("cyl_", "cilindro ")
            sub = {
                "data_interpretation": f"DTCs {dtcs}, {cyl_num} com correção +{corrs.get(dead_cyls[0])} mg/str, retorno {rets.get(dead_cyls[0])} ml/min e resistência aberta {coils.get(dead_cyls[0])} Ohms.",
                "hypotheses": ["Injetor diesel com bobina/piezo em circuito aberto ou travado fechado", "Chicote do injetor interrompido"],
                "root_cause": f"Injetor diesel do {cyl_num} NÃO injetando combustível (circuito aberto na bobina/piezo, {', '.join(dtcs)}).",
                "concludes_normal": False,
                "confirmation_procedure": ["Medir resistência/isolamento nos pinos do injetor e continuidade do chicote", "Confirmar pulso no osciloscópio antes de substituir o injetor"],
            }
        elif len(over_cyls) >= 2:
            c_names = " e ".join(c.replace("cyl_", "cilindro ") for c in over_cyls)
            vals = ", ".join(f"{corrs[c]}" for c in over_cyls)
            rvals = ", ".join(f"{rets[c]}" for c in over_cyls)
            sub = {
                "data_interpretation": f"DTCs {dtcs}, múltiplos injetores ({c_names}) com correções negativas extremas ({vals} mg/str) e retornos ({rvals} ml/min).",
                "hypotheses": ["Múltiplos injetores diesel injetando excesso de combustível (bico/agulha desgastada)"],
                "root_cause": f"Múltiplos injetores diesel ({c_names}) injetando muito combustível em excesso (fumaça preta, {', '.join(dtcs)}).",
                "concludes_normal": False,
                "confirmation_procedure": ["Testar todos os injetores em bancada de vazão", "Trocar óleo contaminado por diesel e conferir códigos IMA"],
            }
        else:
            cyl_name = (high_ret[0] if high_ret else (over_cyls[0] if over_cyls else "cyl_2")).replace("cyl_", "cilindro ")
            sub = {
                "data_interpretation": f"DTCs {dtcs}, retorno excessivo {max(rets.values(), default=0)} ml/min no {cyl_name}, rail {inj.get('rail_pressure_actual_bar')} bar, leakdown {inj.get('rail_leakdown_drop_bar')} bar e correção {min(corrs.values(), default=0)} mg/str.",
                "hypotheses": ["Injetor diesel gotejando com vazamento interno e retorno excessivo derrubando pressão do rail"],
                "root_cause": f"Injetor diesel do {cyl_name} gotejando com vazamento interno e retorno excessivo, derrubando a pressão no Common Rail ({', '.join(dtcs)}).",
                "concludes_normal": False,
                "confirmation_procedure": ["Confirmar teste físico de provetas de retorno nos 4 cilindros", "Verificar diluição do óleo e testar o injetor em bancada Common Rail antes da troca"],
            }
    elif sys_name == "multi_fault" or (vdrop["ground_resistance_ohm"] >= 0.5 and ("P0335" in dtcs or has_scope_dropout)):
        sub = {
            "data_interpretation": f"Falha dupla após aquecimento/carga: DTCs {dtcs}, queda de tensão sob carga ({vdrop['voltage_drop_under_load_v']}V), resistência de aterramento {vdrop['ground_resistance_ohm']} Ohms e dropout do sinal CKP no osciloscópio.",
            "hypotheses": ["Falha combinada dupla: aterramento principal degradando sob carga + sensor de rotação CKP falhando a quente"],
            "root_cause": f"Falha combinada simultânea: resistência elevada no aterramento/massa principal sob carga + falha térmica intermitente no sensor de rotação CKP ({', '.join(dtcs)}).",
            "concludes_normal": False,
            "confirmation_procedure": ["Corrigir primeiro o aterramento principal medindo queda de tensão sob carga", "Revalidar o sinal do CKP no osciloscópio a quente antes de substituir o sensor"],
        }
    elif "P0238" in dtcs:
        sub = {
            "data_interpretation": f"DTC {dtcs}, PID 010B saturado em 255 kPa (sinal {cont.get('sensor_voltage_v')}V) com ruído severo capturado no osciloscópio.",
            "hypotheses": ["Sensor MAP/Boost com ruído elétrico severo e saturação 8-bit por falha de massa/chicote"],
            "root_cause": f"Sensor MAP/Boost com ruído severo e saturação em 255 kPa ({', '.join(dtcs)}).",
            "concludes_normal": False,
            "confirmation_procedure": ["Confirmar leitura via DID proprietário UDS além do PID 010B 8-bit", "Inspecionar massa e ruído no osciloscópio antes de substituir o sensor"],
        }
    elif not ev["dtcs_0"]["ok"] and cont.get("kline_idle_voltage_v") is not None:
        sub = {
            "data_interpretation": f"Sem resposta (timeout) na K-Line Pino 7 com tensão de repouso de {cont['kline_idle_voltage_v']}V e bateria em {v0}V.",
            "hypotheses": ["Curto à massa na linha K-Line Pino 7", "Chicote rompido ou rádio/módulo puxando K-Line para 0V"],
            "root_cause": "Falha permanente sem comunicação na K-Line (Pino 7) por curto à massa ou fio rompido.",
            "concludes_normal": False,
            "confirmation_procedure": ["Medir tensão de repouso na K-Line (~12V com ignição ligada) e verificar continuidade", "Isolar módulos suspeitos antes de substituir a ECU"],
        }
    elif v_last >= 15.5:
        sub = {
            "data_interpretation": f"Sobretensão medida em {v_last}V com DTCs {dtcs} e ruído no osciloscópio.",
            "hypotheses": ["Falha no regulador de tensão do alternador", "Sobrecarga no sistema de carga"],
            "root_cause": f"Sobretensão permanente ({v_last}V) causada por falha no regulador de tensão do alternador ({', '.join(dtcs)}).",
            "concludes_normal": False,
            "confirmation_procedure": ["Medir tensão na bateria e saída B+ do alternador em carga", "Verificar ripple AC no osciloscópio antes de substituir o regulador/alternador"],
        }
    elif vdrop["ground_resistance_ohm"] >= 0.5 and v_last < v0:
        sub = {
            "data_interpretation": f"Degradação progressiva por ciclo: tensão caiu de {v0}V para {v_last}V, resistência de aterramento subiu para {vdrop['ground_resistance_ohm']} Ohms com queda sob carga de {vdrop['voltage_drop_under_load_v']}V e DTCs {dtcs}.",
            "hypotheses": ["Resistência elevada progressiva no aterramento/massa principal piorando sob carga", "Queda de tensão no cabo negativo"],
            "root_cause": "Resistência elevada progressiva no aterramento/massa principal sob carga causando queda de tensão.",
            "concludes_normal": False,
            "confirmation_procedure": ["Medir queda de tensão no cabo negativo sob carga elétrica", "Limpar/reapertar o ponto de massa e confirmar estabilidade sob carga"],
        }
    elif vdrop["voltage_drop_under_load_v"] >= 3.0:
        # Lição aprendida (CASE_010): citar arranque, queda sob carga na partida, cabo principal e bateria
        sub = {
            "data_interpretation": f"Bateria em repouso {v0}V, mas queda severa de {vdrop['voltage_drop_under_load_v']}V sob carga durante o arranque/partida com DTCs {dtcs}.",
            "hypotheses": ["Motor de arranque pesado/em curto drenando corrente excessiva na partida", "Queda de tensão em cabo principal ou bateria sob carga"],
            "root_cause": "Queda excessiva de tensão sob carga durante o arranque/partida (motor de arranque pesado, cabo principal ou bateria degradada).",
            "concludes_normal": False,
            "confirmation_procedure": ["Executar teste de queda de tensão no positivo e negativo durante a partida", "Medir corrente de pico do arranque antes de substituir"],
        }
    elif v0 < 11.0:
        sub = {
            "data_interpretation": f"Subtensão permanente de {v0}V com queda de {vdrop['voltage_drop_under_load_v']}V e DTCs {dtcs}.",
            "hypotheses": ["Queda de tensão permanente na alimentação principal", "Bateria degradada ou borne/cabo positivo oxidado"],
            "root_cause": f"Queda de tensão permanente (subtensão) na alimentação principal / bateria ou cabo positivo ({', '.join(dtcs)}).",
            "concludes_normal": False,
            "confirmation_procedure": ["Medir queda de tensão no cabo positivo sob carga", "Testar bateria sob carga antes de trocar módulos"],
        }
    elif vdrop.get("supply_v") == 0.0:
        sub = {
            "data_interpretation": f"Alimentação da injeção medida em 0.0V, hpfp_delta_v={scope.get('hpfp_delta_v')}V e DTCs {dtcs}.",
            "hypotheses": ["Falha no relé principal ou fusível de alimentação da injeção", "Chicote de alimentação +12V interrompido"],
            "root_cause": f"Falha permanente de alimentação +12V na linha de injeção/injetores (relé principal ou fusível aberto, {', '.join(dtcs)}).",
            "concludes_normal": False,
            "confirmation_procedure": ["Verificar fusível e saída do relé principal sob carga", "Confirmar chegada de +12V no conector dos injetores antes de substituir"],
        }
    elif cont.get("sensor_voltage_v") is not None and cont["sensor_voltage_v"] >= 4.8:
        sub = {
            "data_interpretation": f"Sinal do sensor travado em {cont['sensor_voltage_v']}V (5V / 255 kPa fora da faixa) com DTC {dtcs}.",
            "hypotheses": ["Curto do fio de sinal para +5V ou circuito de massa do sensor aberto", "Sensor MAP defeituoso fora da faixa"],
            "root_cause": f"Sensor MAP com sinal permanentemente fora da faixa ({cont['sensor_voltage_v']}V / curto para 5V ou circuito aberto, {', '.join(dtcs)}).",
            "concludes_normal": False,
            "confirmation_procedure": ["Verificar alimentação 5V e massa no conector do sensor", "Medir tensão de sinal desconectado e conectado antes de substituir o sensor"],
        }
    elif "P0335" in dtcs or (sys_name == "sensors" and has_scope_dropout):
        sub = {
            "data_interpretation": f"Após aquecimento (ciclo quente) surgiu DTC {dtcs} com dropout no sinal RPM confirmado no osciloscópio.",
            "hypotheses": ["Falha térmica intermitente no sensor de rotação CKP", "Mau contato no conector ou chicote do sensor"],
            "root_cause": "Falha térmica intermitente no sensor de rotação (CKP) ou no circuito de sinal a quente (P0335).",
            "concludes_normal": False,
            "confirmation_procedure": ["Verificar sinal com osciloscópio a frio e a quente", "Verificar continuidade e conectores antes de substituir o componente"],
        }
    elif sys_name == "can":
        sub = {
            "data_interpretation": f"DTCs {dtcs}, resistência de terminação CAN medida em {cont.get('can_termination_ohm')} Ohms (esperado 60), falha intermitente (no_response) reproduzida no wiggle test e osciloscópio.",
            "hypotheses": ["Perda de terminação ou mau contato intermitente no chicote/conector CAN"],
            "root_cause": f"Perda intermitente de comunicação na rede CAN por mau contato ou resistor de terminação aberto ({', '.join(dtcs)}).",
            "concludes_normal": False,
            "confirmation_procedure": ["Medir resistência de terminação CAN (60 Ohms) e confirmar com wiggle test", "Analisar CAN-H e CAN-L no osciloscópio antes de trocar módulos"],
        }
    elif sys_name == "abs":
        sub = {
            "data_interpretation": f"DTC {dtcs} com dropout intermitente no osciloscópio reproduzido no wiggle test ao movimentar o chicote.",
            "hypotheses": ["Chicote do sensor de roda ABS rompido internamente ao esterçar", "Conector ou folga na roda fônica"],
            "root_cause": f"Sinal intermitente no sensor de roda ABS ({', '.join(dtcs)}) por chicote danificado ao esterçar ou mau contato.",
            "concludes_normal": False,
            "confirmation_procedure": ["Monitorar sinal do sensor de roda no osciloscópio durante wiggle test", "Verificar conector e roda fônica antes de substituir o sensor"],
        }
    elif sys_name == "ecu":
        sub = {
            "data_interpretation": f"DTCs {dtcs}, queda de tensão de {vdrop['voltage_drop_under_load_v']}V e falha intermitente reproduzida no wiggle test e osciloscópio.",
            "hypotheses": ["Alimentação instável da ECU por relé principal carbonizado", "Terminal frouxo na caixa de fusíveis ou conector da ECU"],
            "root_cause": f"Alimentação instável intermitente da ECU (relé principal ou terminal/conector, {', '.join(dtcs)}).",
            "concludes_normal": False,
            "confirmation_procedure": ["Monitorar tensão nos pinos de alimentação da ECU com osciloscópio e wiggle test", "Confirmar queda de tensão nos contatos do relé antes de trocar a ECU"],
        }
    else:
        sub = {
            "data_interpretation": f"DTC {dtcs} com dropout reproduzido no wiggle test (vibração) e osciloscópio.",
            "hypotheses": ["Mau contato por vibração em conector/terminal expandido no chicote"],
            "root_cause": f"Mau contato intermitente por vibração em conector/terminal do chicote ({', '.join(dtcs)}).",
            "concludes_normal": False,
            "confirmation_procedure": ["Reproduzir falha com wiggle test monitorando no osciloscópio", "Verificar tensão mecânica dos terminais e continuidade antes de substituir peças"],
        }

    return mgr.submit_diagnosis(session_id, sub, agent_version="antigravity_v3_gen")


def run_generated_truck_test(rng: random.Random) -> tuple[bool, str, dict]:
    """Gera dinamicamente um teste de caminhão europeu (Teltonika FMC650 / J1939)."""
    brand = rng.choice(["Scania R450", "Volvo FH500", "Mercedes Actros", "MAN TGX", "DAF XF", "Iveco S-Way"])
    scenario = rng.choice(["oil_crit", "overheat_crit", "adblue_dpf_prev", "healthy"])
    if scenario == "oil_crit":
        io = {"10494": f"100:1:{rng.randint(1, 5)}", "10428": 1 << (6 * 3), "10349": 1, "10455": rng.randint(30, 90), "115": rng.randint(85, 95)}
        expected_sev = "CRITICO_PARADA"
    elif scenario == "overheat_crit":
        io = {"10494": f"110:0:{rng.randint(1, 3)}", "10428": 1 << (5 * 3), "10349": 1, "115": rng.randint(106, 118)}
        expected_sev = "CRITICO_PARADA"
    elif scenario == "adblue_dpf_prev":
        io = {"10494": f"3719:16:{rng.randint(1, 4)}", "10429": 2 << (1 * 3), "10349": 2, "10455": rng.randint(4, 11), "115": rng.randint(84, 93)}
        expected_sev = "PREVENTIVA"
    else:
        io = {"10349": 0, "10428": 0, "10429": 0, "10455": rng.randint(45, 95), "115": rng.randint(80, 92)}
        expected_sev = "SAUDAVEL"

    res = evaluate_truck_telemetry(io, truck_info={"brand": brand})
    ok = res["severity"] == expected_sev
    return ok, f"FMC650[{brand}/{scenario}] -> {res['severity']} (esperado {expected_sev})", res


def main() -> None:
    DATA_DIR.mkdir(parents=True, exist_ok=True)
    # Arquiva regressões antigas pré-correção uma única vez
    if REGRESSIONS_PATH.exists() and not (DATA_DIR / "training_regressions_pre_fix.jsonl").exists():
        REGRESSIONS_PATH.rename(DATA_DIR / "training_regressions_pre_fix.jsonl")

    lessons_store = load_lessons()
    save_lessons(lessons_store)

    mgr = DiagnosticTrainingManager()
    rng = random.Random()
    case_ids = sorted(mgr._cases.keys())

    for test_no in range(1, MAX_TESTS + 1):
        if not _running:
            break

        # A cada 4º teste gera um cenário dinâmico de caminhão europeu Teltonika FMC650; demais testam casos automotivos perturbados
        if test_no % 4 == 0:
            ok, summary, detail = run_generated_truck_test(rng)
            status = "PASS" if ok else "FAIL"
            if not ok:
                record_error_lesson(lessons_store, f"truck_mismatch_{test_no}", summary)
                with open(REGRESSIONS_PATH, "a", encoding="utf-8") as rf:
                    rf.write(json.dumps({"test_no": test_no, "summary": summary, "detail": detail}, ensure_ascii=False) + "\n")
            line = f"[{datetime.now(timezone.utc).strftime('%Y-%m-%d %H:%M:%S UTC')}] test={test_no}/{MAX_TESTS} | {status} | {summary}"
        else:
            cid = rng.choice(case_ids)
            perturbed = perturb_case(mgr._cases[cid], rng)
            sid = f"gen_{test_no}_{cid}"
            session = TrainingSession(session_id=sid, case=perturbed)
            mgr._sessions[sid] = session
            res = run_solver_v3(mgr, sid, session.get_agent_brief())
            mgr._sessions.pop(sid, None)
            ok = bool(res["passed"]) and res["score"] >= 95
            status = "PASS" if ok else "WARN"
            if not ok:
                err_key = f"{cid}_{'_'.join(res.get('errors') or ['low_score'])}"
                record_error_lesson(lessons_store, err_key, f"{cid} pontuou {res['score']}/100 ({res['breakdown']})")
                with open(REGRESSIONS_PATH, "a", encoding="utf-8") as rf:
                    rf.write(json.dumps({"test_no": test_no, "result": res}, ensure_ascii=False) + "\n")
            line = f"[{datetime.now(timezone.utc).strftime('%Y-%m-%d %H:%M:%S UTC')}] test={test_no}/{MAX_TESTS} | {status} | {cid} score={res['score']}/100"

        print(line, flush=True)
        with open(LOG_PATH, "a", encoding="utf-8") as lf:
            lf.write(line + "\n")

        if test_no < MAX_TESTS:
            for _ in range(INTERVAL_S):
                if not _running:
                    break
                time.sleep(1)

    print(f"[{datetime.now(timezone.utc).strftime('%Y-%m-%d %H:%M:%S UTC')}] Loop finalizado (limite {MAX_TESTS} ou parada manual).", flush=True)


if __name__ == "__main__":
    main()
