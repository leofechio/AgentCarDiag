"""
fleet_degradation_engine.py — Sprint 2: Motor de Degradação Silenciosa + Dinheiro Salvo (€)
Detecta tendências de falha 7–14 dias ANTES da luz acender no painel (MIL/DTC)
comparando cada caminhão com sua própria linha de base histórica, e contabiliza
os euros (€) economizados em quebras evitadas sem duplicação em janela de 24h.
"""

from __future__ import annotations

import json
import os
import threading
from datetime import datetime, timedelta, timezone
from pathlib import Path
from typing import Any, Dict, List, Optional

_BASE_SERVER_DIR = Path(__file__).resolve().parents[2]
DEFAULT_STORE_PATH = _BASE_SERVER_DIR / "data" / "fleet_baselines.json"
MAX_SAMPLES_PER_TRUCK = 60
DEDUP_WINDOW_HOURS = 24

# Custos médios realistas de quebra evitada em caminhão pesado na Europa (€)
SAVINGS_CATALOG_EUR: Dict[str, Dict[str, Any]] = {
    "COOLING_DRIFT": {
        "title": "Degradação silenciosa de arrefecimento (pré-superaquecimento)",
        "savings_eur": 8500,
        "lead_time": "7–14 dias antes da pane",
        "action": "Agendar inspeção de radiador, termostato, bomba d'água e líquido no fim de semana.",
    },
    "DPF_SATURATION_TREND": {
        "title": "Saturação progressiva do filtro DPF (antes do modo de emergência)",
        "savings_eur": 3200,
        "lead_time": "5–10 dias antes do limp-mode",
        "action": "Programar regeneração forçada/limpeza preventiva do DPF e checar sensor diferencial.",
    },
    "CHARGING_DEGRADATION": {
        "title": "Queda progressiva de bateria/alternador (risco de não dar partida)",
        "savings_eur": 1800,
        "lead_time": "3–7 dias antes da falha de partida",
        "action": "Testar alternador sob carga e baterias na base para evitar guincho pesado em rota.",
    },
    "INJECTOR_BALANCE_DRIFT": {
        "title": "Deriva progressiva de correção de injetor diesel",
        "savings_eur": 6500,
        "lead_time": "7–15 dias antes de dano em pistão/DPF",
        "action": "Executar teste de retorno e balanço de injetores na bancada antes de furar pistão.",
    },
    "CRITICO_PARADA_PREVENTED": {
        "title": "Parada crítica em tempo real (óleo/arrefecimento/luz vermelha)",
        "savings_eur": 12000,
        "lead_time": "Intervenção imediata em rota",
        "action": "Motor desligado a tempo antes da fundição do bloco.",
    },
}


class FleetDegradationEngine:
    """Rastreia linha de base por caminhão, detecta degradação silenciosa e calcula € salvos."""

    def __init__(self, store_path: Optional[Path] = None) -> None:
        self.store_path = Path(store_path) if store_path else DEFAULT_STORE_PATH
        self._lock = threading.Lock()
        self._state: Dict[str, Any] = self._load()

    def _load(self) -> Dict[str, Any]:
        if self.store_path.exists():
            try:
                with open(self.store_path, "r", encoding="utf-8") as f:
                    data = json.load(f)
                if isinstance(data, dict) and "trucks" in data and "savings_events" in data:
                    return data
            except (OSError, json.JSONDecodeError):
                pass
        return {"trucks": {}, "savings_events": []}

    def _save(self) -> None:
        self.store_path.parent.mkdir(parents=True, exist_ok=True)
        tmp = self.store_path.with_suffix(".tmp")
        with open(tmp, "w", encoding="utf-8") as f:
            json.dump(self._state, f, indent=2, ensure_ascii=False)
        os.replace(tmp, self.store_path)

    def _record_saving_once(
        self,
        truck_id: str,
        code: str,
        now: datetime,
        plate: str = "",
        detail: str = "",
    ) -> Optional[Dict[str, Any]]:
        meta = SAVINGS_CATALOG_EUR.get(code)
        if not meta:
            return None
        cutoff = now - timedelta(hours=DEDUP_WINDOW_HOURS)
        for ev in self._state["savings_events"]:
            if ev["truck_id"] == truck_id and ev["code"] == code:
                try:
                    ev_dt = datetime.fromisoformat(ev["timestamp"])
                    if ev_dt >= cutoff:
                        return None  # Já contabilizado nas últimas 24h (anti-inflação)
                except ValueError:
                    pass
        event = {
            "timestamp": now.isoformat(),
            "truck_id": truck_id,
            "plate": plate or truck_id,
            "code": code,
            "title": meta["title"],
            "savings_eur": int(meta["savings_eur"]),
            "lead_time": meta["lead_time"],
            "detail": detail,
        }
        self._state["savings_events"].insert(0, event)
        if len(self._state["savings_events"]) > 500:
            self._state["savings_events"] = self._state["savings_events"][:500]
        return event

    def record_critical_prevention(
        self,
        truck_id: str,
        plate: str = "",
        detail: str = "Alerta CRITICO_PARADA via Teltonika FMC650",
    ) -> Optional[Dict[str, Any]]:
        now = datetime.now(timezone.utc)
        with self._lock:
            ev = self._record_saving_once(truck_id, "CRITICO_PARADA_PREVENTED", now, plate=plate, detail=detail)
            if ev:
                self._save()
            return ev

    def record_sample(
        self,
        truck_id: str,
        sample: Dict[str, Any],
        truck_info: Optional[Dict[str, Any]] = None,
    ) -> Dict[str, Any]:
        """
        Registra uma amostra de telemetria e avalia 4 tendências de degradação silenciosa
        (antes de qualquer luz MIL ou DTC crítico acender no painel).
        """
        now = datetime.now(timezone.utc)
        info = truck_info or {}
        plate = str(info.get("plate") or truck_id)
        model = str(info.get("model") or "Caminhão Europeu")

        clean_sample: Dict[str, Any] = {"timestamp": now.isoformat()}
        for field in (
            "coolant_temp_c",
            "dpf_soot_pct",
            "dpf_diff_pressure_kpa",
            "battery_voltage_v",
            "injector_max_corr_mg",
            "system_voltage_nominal",
        ):
            if sample.get(field) is not None:
                clean_sample[field] = float(sample[field])

        with self._lock:
            truck = self._state["trucks"].setdefault(
                truck_id,
                {"truck_id": truck_id, "plate": plate, "model": model, "samples": [], "warnings": []},
            )
            if info.get("plate"):
                truck["plate"] = plate
            if info.get("model"):
                truck["model"] = model
            truck["last_seen"] = now.isoformat()
            truck["samples"].append(clean_sample)
            if len(truck["samples"]) > MAX_SAMPLES_PER_TRUCK:
                truck["samples"] = truck["samples"][-MAX_SAMPLES_PER_TRUCK:]

            warnings = self._analyze_trends(truck["samples"])
            truck["warnings"] = warnings

            new_savings: List[Dict[str, Any]] = []
            for w in warnings:
                ev = self._record_saving_once(
                    truck_id=truck_id,
                    code=w["code"],
                    now=now,
                    plate=truck["plate"],
                    detail=w["evidence"],
                )
                if ev:
                    new_savings.append(ev)

            self._save()
            return {
                "truck_id": truck_id,
                "plate": truck["plate"],
                "samples_count": len(truck["samples"]),
                "silent_warnings": warnings,
                "new_savings_recorded": new_savings,
                "total_fleet_savings_eur": self._total_savings_eur_unlocked(),
            }

    def _analyze_trends(self, samples: List[Dict[str, Any]]) -> List[Dict[str, Any]]:
        warnings: List[Dict[str, Any]] = []
        if len(samples) < 3:
            return warnings

        # 1. Arrefecimento (COOLING_DRIFT): sobe >= +6°C sobre linha de base inicial e >= 94°C (antes do alarme de 105°C)
        temps = [s["coolant_temp_c"] for s in samples if "coolant_temp_c" in s]
        if len(temps) >= 3:
            baseline_t = sum(temps[:2]) / 2.0
            recent_t = sum(temps[-2:]) / 2.0
            delta_t = round(recent_t - baseline_t, 1)
            if delta_t >= 6.0 and recent_t >= 94.0:
                meta = SAVINGS_CATALOG_EUR["COOLING_DRIFT"]
                warnings.append({
                    "code": "COOLING_DRIFT",
                    "severity": "DEGRADACAO_SILENCIOSA",
                    "title": meta["title"],
                    "evidence": f"Base {baseline_t:.1f}°C -> Recente {recent_t:.1f}°C (+{delta_t:.1f}°C antes da luz vermelha de 105°C).",
                    "lead_time": meta["lead_time"],
                    "estimated_savings_eur": meta["savings_eur"],
                    "action": meta["action"],
                })

        # 2. DPF (DPF_SATURATION_TREND): fuligem subindo >= +15% e >= 70% OU pressão diferencial subindo >= +10 kPa
        soots = [s["dpf_soot_pct"] for s in samples if "dpf_soot_pct" in s]
        diffs = [s["dpf_diff_pressure_kpa"] for s in samples if "dpf_diff_pressure_kpa" in s]
        dpf_ev = None
        if len(soots) >= 3 and (soots[-1] - soots[0]) >= 15.0 and soots[-1] >= 70.0:
            dpf_ev = f"Fuligem DPF subiu de {soots[0]:.0f}% para {soots[-1]:.0f}%."
        elif len(diffs) >= 3 and (diffs[-1] - diffs[0]) >= 10.0 and diffs[-1] >= 18.0:
            dpf_ev = f"Pressão diferencial DPF subiu de {diffs[0]:.1f} para {diffs[-1]:.1f} kPa."
        if dpf_ev:
            meta = SAVINGS_CATALOG_EUR["DPF_SATURATION_TREND"]
            warnings.append({
                "code": "DPF_SATURATION_TREND",
                "severity": "DEGRADACAO_SILENCIOSA",
                "title": meta["title"],
                "evidence": dpf_ev,
                "lead_time": meta["lead_time"],
                "estimated_savings_eur": meta["savings_eur"],
                "action": meta["action"],
            })

        # 3. Bateria / Alternador (CHARGING_DEGRADATION): 24V (< 26.8V) ou 12V (< 13.4V) em queda >= 1.0V
        volts = [s["battery_voltage_v"] for s in samples if "battery_voltage_v" in s]
        if len(volts) >= 3:
            is_24v = max(volts) >= 18.0
            low_limit = 26.8 if is_24v else 13.4
            drop = round(volts[0] - volts[-1], 2)
            if drop >= 1.0 and volts[-1] < low_limit:
                meta = SAVINGS_CATALOG_EUR["CHARGING_DEGRADATION"]
                warnings.append({
                    "code": "CHARGING_DEGRADATION",
                    "severity": "DEGRADACAO_SILENCIOSA",
                    "title": meta["title"],
                    "evidence": f"Tensão caiu de {volts[0]:.2f}V para {volts[-1]:.2f}V (-{drop:.2f}V, abaixo de {low_limit}V).",
                    "lead_time": meta["lead_time"],
                    "estimated_savings_eur": meta["savings_eur"],
                    "action": meta["action"],
                })

        # 4. Injetor Diesel (INJECTOR_BALANCE_DRIFT): correção máxima subindo >= +1.5 mg/st e >= 2.8 mg/st
        injs = [s["injector_max_corr_mg"] for s in samples if "injector_max_corr_mg" in s]
        if len(injs) >= 3 and (injs[-1] - injs[0]) >= 1.5 and injs[-1] >= 2.8:
            meta = SAVINGS_CATALOG_EUR["INJECTOR_BALANCE_DRIFT"]
            warnings.append({
                "code": "INJECTOR_BALANCE_DRIFT",
                "severity": "DEGRADACAO_SILENCIOSA",
                "title": meta["title"],
                "evidence": f"Correção máxima de injetor subiu de {injs[0]:.2f} para {injs[-1]:.2f} mg/st.",
                "lead_time": meta["lead_time"],
                "estimated_savings_eur": meta["savings_eur"],
                "action": meta["action"],
            })

        return warnings

    def _total_savings_eur_unlocked(self) -> int:
        return sum(int(e.get("savings_eur", 0)) for e in self._state["savings_events"])

    def get_savings_dashboard(self) -> Dict[str, Any]:
        with self._lock:
            trucks = list(self._state["trucks"].values())
            events = list(self._state["savings_events"])
            active_warnings = []
            for t in trucks:
                for w in t.get("warnings", []):
                    active_warnings.append({
                        "truck_id": t["truck_id"],
                        "plate": t.get("plate", t["truck_id"]),
                        "model": t.get("model", ""),
                        **w,
                    })
            return {
                "currency": "EUR",
                "total_trucks_monitored": len(trucks),
                "silent_warnings_active": len(active_warnings),
                "prevented_breakdowns_count": len(events),
                "estimated_savings_eur": self._total_savings_eur_unlocked(),
                "active_warnings": active_warnings[:30],
                "recent_savings_events": events[:20],
            }


fleet_degradation_engine = FleetDegradationEngine()
