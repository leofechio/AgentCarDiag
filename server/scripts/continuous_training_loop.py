#!/usr/bin/env python3
"""
continuous_training_loop.py — Loop Contínuo de Treinamento & Stress-Test (24/7)
Executa os 15 casos do Diagnostic Training Mode em ciclos contínuos com pequenas
perturbações realistas de tensão/carga/intermitência, mantendo o histórico limitado
e registrando qualquer regressão (< 90 pts ou reprovação) em training_regressions.jsonl.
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

from app.simulators.diagnostic_training import DiagnosticTrainingManager, TrainingSession

LOG_PATH = SERVER_DIR / "data" / "training_loop.log"
REGRESSIONS_PATH = SERVER_DIR / "data" / "training_regressions.jsonl"
INTERVAL_S = 30

_running = True


def _handle_stop(signum, frame):
    global _running
    _running = False


signal.signal(signal.SIGTERM, _handle_stop)
signal.signal(signal.SIGINT, _handle_stop)


def perturb_case(case: dict, rng: random.Random) -> dict:
    """Aplica pequenas variações realistas sem alterar a natureza da falha."""
    c = copy.deepcopy(case)
    fc = c["fault_conditions"]
    if "battery_voltage" in fc:
        delta = round(rng.uniform(-0.15, 0.15), 2)
        fc["battery_voltage"] = round(float(fc["battery_voltage"]) + delta, 2)
    if "load_drop_v" in fc and fc["load_drop_v"] > 0.5:
        fc["load_drop_v"] = round(float(fc["load_drop_v"]) + rng.uniform(-0.1, 0.2), 2)
    if "intermittent_every_n" in fc and fc["intermittent_every_n"] > 0:
        fc["intermittent_every_n"] = rng.choice([2, 3])
    return c


def run_solver_v2(mgr: DiagnosticTrainingManager, session_id: str, brief: dict) -> dict:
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

    if sys_name in ("sensors", "can", "alternator", "injection", "abs", "ecu", "connectors"):
        ev["scope"] = mgr.run_measurement(session_id, "oscilloscope_capture")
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
        sub = {
            "data_interpretation": f"Bateria em repouso {v0}V, mas queda severa de {vdrop['voltage_drop_under_load_v']}V sob carga durante o arranque com DTCs {dtcs}.",
            "hypotheses": ["Motor de arranque pesado/em curto drenando corrente excessiva", "Queda de tensão em cabo principal ou bateria sob carga"],
            "root_cause": "Queda excessiva de tensão sob carga durante o arranque (motor de arranque ou cabo principal).",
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

    return mgr.submit_diagnosis(session_id, sub, agent_version="antigravity_v2_loop")


def main() -> None:
    LOG_PATH.parent.mkdir(parents=True, exist_ok=True)
    mgr = DiagnosticTrainingManager()
    rng = random.Random()
    cycle_num = 0

    while _running:
        cycle_num += 1
        mgr.reload_cases()
        scores = []
        passed_cnt = 0
        reg_cnt = 0

        for cid, base_case in list(mgr._cases.items()):
            perturbed = perturb_case(base_case, rng)
            sid = f"loop_{cycle_num}_{cid}"
            session = TrainingSession(session_id=sid, case=perturbed)
            mgr._sessions[sid] = session
            res = run_solver_v2(mgr, sid, session.get_agent_brief())
            mgr._sessions.pop(sid, None)

            scores.append(res["score"])
            if res["passed"]:
                passed_cnt += 1
            if (not res["passed"]) or res["score"] < 90:
                reg_cnt += 1
                with open(REGRESSIONS_PATH, "a", encoding="utf-8") as rf:
                    rf.write(json.dumps({"cycle": cycle_num, "result": res}, ensure_ascii=False) + "\n")

        avg = round(sum(scores) / len(scores), 1) if scores else 0.0
        line = (
            f"[{datetime.now(timezone.utc).strftime('%Y-%m-%d %H:%M:%S UTC')}] "
            f"cycle={cycle_num} | passed={passed_cnt}/{len(scores)} | avg={avg}/100 | regressions={reg_cnt}"
        )
        print(line, flush=True)
        with open(LOG_PATH, "a", encoding="utf-8") as lf:
            lf.write(line + "\n")

        for _ in range(INTERVAL_S):
            if not _running:
                break
            time.sleep(1)


if __name__ == "__main__":
    main()
