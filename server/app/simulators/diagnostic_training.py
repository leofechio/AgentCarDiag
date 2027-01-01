"""
diagnostic_training.py — Laboratório de Treinamento Diagnóstico (v1)
Aproveita o `automotive_simulator.py` existente para apresentar casos ao agente,
controlar falhas permanentes, intermitentes e progressivas/ocultas, e manter o
gabarito estritamente isolado até o momento da avaliação.
"""

from __future__ import annotations

import json
import threading
import uuid
from pathlib import Path
from typing import Any, Dict, List, Optional

from app.simulators.automotive_simulator import (
    SimulatedECU,
    SimulatedOscilloscope,
    SimulatedVCIAdapter,
    SimulatedVehicle,
)
from app.simulators.diagnostic_evaluator import DiagnosticEvaluator


_BASE_SERVER_DIR = Path(__file__).resolve().parents[2]
DEFAULT_CASES_DIR = (
    _BASE_SERVER_DIR / "training_cases"
    if (_BASE_SERVER_DIR / "training_cases").exists()
    else _BASE_SERVER_DIR / "data" / "training_cases"
)


class TrainingSession:
    """Sessão isolada de treinamento diagnóstico ligada ao simulador automotivo."""

    def __init__(self, session_id: str, case: Dict[str, Any]) -> None:
        self.session_id = session_id
        self._case = case  # PRIVADO: nunca expor expected_diagnosis/fault_conditions ao agente
        self.cycle = 0
        self.submitted = False
        self._submit_lock = threading.Lock()
        self.evidence_log: List[Dict[str, Any]] = []
        self.adapter = self._build_simulator(case)

    def _build_simulator(self, case: Dict[str, Any]) -> SimulatedVCIAdapter:
        vp = case["vehicle_profile"]
        fc = case["fault_conditions"]
        init = case["initial_data"]

        vehicle = SimulatedVehicle(
            name=vp["name"],
            vin=vp["vin"],
            battery_voltage=float(fc.get("battery_voltage", init.get("battery_voltage_idle", 12.6))),
            protocol=vp.get("protocol", "ISO_15765_4_CAN_11B_500K"),
        )
        dtcs = [(code, int(st)) for code, st in init.get("dtcs", [])]
        pids = dict(init.get("pids", {}))
        obd_pin = int(fc.get("kline_pin", 6 if "CAN" in vehicle.protocol else 7))
        ecu = SimulatedECU(
            ecu_id="ECM_SIM",
            name=f"ECU {vp['name']}",
            tx_id="7E0",
            rx_id="7E8",
            protocol=vehicle.protocol,
            obd_pin=obd_pin,
            vin=vp["vin"],
            dtcs=dtcs,
            pids=pids,
            timeout_mode=bool(fc.get("timeout_mode", False)),
            intermittent_every_n=int(fc.get("intermittent_every_n", 0)),
        )
        vehicle.add_ecu(ecu)
        adapter = SimulatedVCIAdapter(vehicle=vehicle, adapter_id=f"train_{self.session_id[:8]}")
        adapter.connect()
        adapter.initialize()
        adapter.select_protocol(vehicle.protocol, obd_pin=obd_pin)
        return adapter

    def _current_step_state(self) -> Dict[str, Any]:
        fc = self._case["fault_conditions"]
        steps = fc.get("progression_steps")
        if not steps:
            return fc
        idx = min(self.cycle, len(steps) - 1)
        merged = dict(fc)
        merged.update(steps[idx])
        return merged

    def get_agent_brief(self) -> Dict[str, Any]:
        """Entrega SOMENTE o contexto que um técnico/agente veria na bancada (sem gabarito!)."""
        init = self._case["initial_data"]
        return {
            "session_id": self.session_id,
            "case_id": self._case["id"],
            "title": self._case["title"],
            "system": self._case["system"],
            "vehicle_profile": dict(self._case["vehicle_profile"]),
            "symptoms": list(init.get("symptoms", [])),
            "cycle": self.cycle,
            "available_actions": [
                "read_battery_voltage",
                "scan_dtcs",
                "read_pid",
                "oscilloscope_capture",
                "voltage_drop_test",
                "continuity_check",
                "wiggle_test",
                "injector_balance_test",
                "aftertreatment_and_air_test",
                "advance_cycle",
            ],
        }

    def run_measurement(self, action: str, params: Optional[Dict[str, Any]] = None) -> Dict[str, Any]:
        params = params or {}
        state = self._current_step_state()
        ecu = self.adapter.vehicle.ecus[0]

        if action == "advance_cycle":
            self.cycle += 1
            state = self._current_step_state()
            self.adapter.vehicle.battery_voltage = float(state.get("battery_voltage", self.adapter.vehicle.battery_voltage))
            if "dtcs" in state:
                ecu.dtcs = [(c, int(s)) for c, s in state["dtcs"]]
            result: Dict[str, Any] = {
                "ok": True,
                "cycle": self.cycle,
                "condition": f"Ciclo operacional #{self.cycle} (aquecimento/carga aplicado).",
                "temp_c": state.get("temp_c", 25 + self.cycle * 30),
                "battery_voltage": self.adapter.vehicle.battery_voltage,
            }
        elif action == "read_battery_voltage":
            v = float(state.get("battery_voltage", self.adapter.vehicle.battery_voltage))
            self.adapter.vehicle.battery_voltage = v
            result = {
                "ok": True,
                "battery_voltage_v": v,
                "cycle": self.cycle,
                "is_simulated": True,
            }
        elif action == "scan_dtcs":
            raw = self.adapter.transact_readonly("03")
            result = {
                "ok": raw.get("ok", False),
                "dtcs": [code for code, _ in ecu.dtcs] if raw.get("ok") else [],
                "raw": raw,
                "cycle": self.cycle,
            }
        elif action == "read_pid":
            pid = str(params.get("pid", "010C")).upper().replace(" ", "")
            raw = self.adapter.transact_readonly(pid)
            result = {"ok": raw.get("ok", False), "pid": pid, "raw": raw, "cycle": self.cycle}
        elif action == "oscilloscope_capture":
            sig = str(state.get("oscilloscope_signal", "healthy_pwm"))
            capture = SimulatedOscilloscope.capture_signal(sig)
            result = {
                "ok": True,
                "cycle": self.cycle,
                "metrics_ch1": capture["metrics_ch1"],
                "metrics_ch2": capture["metrics_ch2"],
                "hpfp_delta_v": capture["hpfp_delta_v"],
                "tooth_offset": capture.get("tooth_offset", 0),
                "dropout_detected": sig == "noisy_intermittent" or bool(state.get("rpm_dropout", False)),
                "is_simulated": True,
            }
        elif action == "voltage_drop_test":
            drop_v = float(state.get("load_drop_v", 0.25))
            gnd_ohm = float(state.get("ground_resistance_ohm", 0.05))
            result = {
                "ok": True,
                "cycle": self.cycle,
                "voltage_drop_under_load_v": drop_v,
                "ground_resistance_ohm": gnd_ohm,
                "supply_v": state.get("injection_supply_v", self.adapter.vehicle.battery_voltage),
            }
        elif action == "continuity_check":
            result = {
                "ok": True,
                "cycle": self.cycle,
                "ground_resistance_ohm": float(state.get("ground_resistance_ohm", 0.05)),
                "can_termination_ohm": state.get("can_termination_ohm"),
                "kline_idle_voltage_v": state.get("kline_voltage_v"),
                "sensor_voltage_v": state.get("sensor_voltage_v"),
            }
        elif action == "wiggle_test":
            intermittent = int(state.get("intermittent_every_n", 0)) > 0
            result = {
                "ok": True,
                "cycle": self.cycle,
                "fault_reproduced": intermittent,
                "observation": (
                    "Queda momentânea de sinal/comunicação reproduzida ao movimentar o chicote."
                    if intermittent
                    else "Sinal estável durante movimentação do chicote."
                ),
            }
        elif action == "injector_balance_test":
            inj = state.get("injector_metrics", {})
            result = {
                "ok": True,
                "cycle": self.cycle,
                "corrections_mg_str": inj.get("corrections_mg_str", {"cyl_1": 0.1, "cyl_2": -0.1, "cyl_3": 0.0, "cyl_4": 0.0}),
                "return_flow_ml_min": inj.get("return_flow_ml_min", {"cyl_1": 18, "cyl_2": 19, "cyl_3": 18, "cyl_4": 19}),
                "rail_pressure_target_bar": inj.get("rail_pressure_target_bar", 300),
                "rail_pressure_actual_bar": inj.get("rail_pressure_actual_bar", 298),
                "rail_leakdown_drop_bar": inj.get("rail_leakdown_drop_bar", 12),
                "coil_resistance_ohm": inj.get("coil_resistance_ohm", {"cyl_1": 0.4, "cyl_2": 0.4, "cyl_3": 0.4, "cyl_4": 0.4}),
            }
        elif action == "aftertreatment_and_air_test":
            air = state.get("air_aftertreatment", {})
            result = {
                "ok": True,
                "cycle": self.cycle,
                "boost_target_bar": air.get("boost_target_bar", 2.1),
                "boost_actual_bar": air.get("boost_actual_bar", 2.08),
                "maf_expected_mg_str": air.get("maf_expected_mg_str", 450),
                "maf_actual_mg_str": air.get("maf_actual_mg_str", 445),
                "egr_command_pct": air.get("egr_command_pct", 0),
                "dpf_diff_pressure_mbar": air.get("dpf_diff_pressure_mbar", 12),
                "dpf_soot_g": air.get("dpf_soot_g", 14),
                "adblue_level_pct": air.get("adblue_level_pct", 75),
                "nox_upstream_ppm": air.get("nox_upstream_ppm", 420),
                "nox_downstream_ppm": air.get("nox_downstream_ppm", 35),
            }
        else:
            return {"ok": False, "error": f"Ação desconhecida: {action}"}

        self.evidence_log.append({"action": action, "params": params, "cycle": self.cycle, "result": result})
        return result


class DiagnosticTrainingManager:
    """Gerencia o banco de casos JSON, sessões ativas e avaliação isolada."""

    def __init__(
        self,
        cases_dir: Optional[Path] = None,
        evaluator: Optional[DiagnosticEvaluator] = None,
    ) -> None:
        self.cases_dir = Path(cases_dir) if cases_dir else DEFAULT_CASES_DIR
        self.evaluator = evaluator or DiagnosticEvaluator()
        self._cases: Dict[str, Dict[str, Any]] = {}
        self._sessions: Dict[str, TrainingSession] = {}
        self.reload_cases()

    def reload_cases(self) -> int:
        self._cases.clear()
        if not self.cases_dir.exists():
            return 0
        for fp in sorted(self.cases_dir.glob("CASE_*.json")):
            with open(fp, "r", encoding="utf-8") as f:
                data = json.load(f)
            self._cases[data["id"]] = data
        return len(self._cases)

    def list_cases(self) -> List[Dict[str, Any]]:
        """Lista metadados seguros para seleção (sem vazar gabarito ou tipo oculto)."""
        return [
            {
                "id": c["id"],
                "title": c["title"],
                "system": c["system"],
                "vehicle": c["vehicle_profile"]["name"],
                "progressive": bool(c.get("progressive", False)),
            }
            for c in self._cases.values()
        ]

    def start_session(self, case_id: str) -> Dict[str, Any]:
        if case_id not in self._cases:
            raise KeyError(f"Caso não encontrado: {case_id}")
        session_id = uuid.uuid4().hex[:12]
        session = TrainingSession(session_id=session_id, case=self._cases[case_id])
        self._sessions[session_id] = session
        return session.get_agent_brief()

    def run_measurement(self, session_id: str, action: str, params: Optional[Dict[str, Any]] = None) -> Dict[str, Any]:
        session = self._get_session(session_id)
        return session.run_measurement(action, params=params)

    def submit_diagnosis(
        self,
        session_id: str,
        submission: Dict[str, Any],
        agent_version: str = "agent_v1",
    ) -> Dict[str, Any]:
        session = self._get_session(session_id)
        with session._submit_lock:
            if session.submitted:
                raise ValueError(f"Sessão '{session_id}' já foi submetida. Inicie uma nova sessão para tentar novamente.")
            session.submitted = True
        return self.evaluator.evaluate(
            case=session._case,
            submission=submission,
            evidence_log=session.evidence_log,
            agent_version=agent_version,
        )

    def get_dashboard(self) -> Dict[str, Any]:
        metrics = self.evaluator.get_dashboard_metrics()
        metrics["available_cases"] = len(self._cases)
        return metrics

    def _get_session(self, session_id: str) -> TrainingSession:
        if session_id not in self._sessions:
            raise KeyError(f"Sessão de treinamento não encontrada: {session_id}")
        return self._sessions[session_id]


training_manager = DiagnosticTrainingManager()
