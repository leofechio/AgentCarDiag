"""
test_fleet_sprint2_degradation.py — Testes E2E da Sprint 2:
Motor de Degradação Silenciosa + Painel "Dinheiro Salvo (€)".
Cobre:
  1. Arrefecimento degradando (86 -> 90 -> 95 -> 98°C, ANTES do alarme de 105°C) -> €8.500 salvos
  2. DPF saturando progressivamente (35% -> 58% -> 76%) -> €3.200 salvos
  3. Bateria/Alternador 24V caindo (27.8V -> 26.9V -> 26.1V) -> €1.800 salvos
  4. Injetor diesel derivando (0.5 -> 1.9 -> 3.1 mg/st) -> €6.500 salvos
  5. Caminhão saudável -> 0 alertas e 0 € falsos
  6. Deduplicação 24h (enviar mesma tendência 5x contabiliza os € apenas 1 vez)
  7. Endpoints FastAPI /trend-sample e /savings-dashboard
"""

from __future__ import annotations

from pathlib import Path
from fastapi.testclient import TestClient

from app.core.fleet_degradation_engine import FleetDegradationEngine
from app.main import app


def test_silent_degradation_all_4_detectors_and_eur_savings(tmp_path: Path):
    eng = FleetDegradationEngine(store_path=tmp_path / "baselines.json")

    # 1. Arrefecimento subindo silenciosamente (ainda abaixo de 105°C!)
    for t in (86.0, 87.0, 94.0, 97.5):
        res_cool = eng.record_sample("TRUCK-COOL", {"coolant_temp_c": t}, {"plate": "1111-AAA"})
    assert any(w["code"] == "COOLING_DRIFT" for w in res_cool["silent_warnings"])

    # 2. DPF saturando progressivamente
    for s in (35.0, 56.0, 76.0):
        res_dpf = eng.record_sample("TRUCK-DPF", {"dpf_soot_pct": s}, {"plate": "2222-BBB"})
    assert any(w["code"] == "DPF_SATURATION_TREND" for w in res_dpf["silent_warnings"])

    # 3. Alternador/Bateria 24V caindo
    for v in (27.8, 26.9, 26.1):
        res_bat = eng.record_sample("TRUCK-BAT", {"battery_voltage_v": v}, {"plate": "3333-CCC"})
    assert any(w["code"] == "CHARGING_DEGRADATION" for w in res_bat["silent_warnings"])

    # 4. Injetor diesel derivando
    for inj in (0.5, 1.8, 3.1):
        res_inj = eng.record_sample("TRUCK-INJ", {"injector_max_corr_mg": inj}, {"plate": "4444-DDD"})
    assert any(w["code"] == "INJECTOR_BALANCE_DRIFT" for w in res_inj["silent_warnings"])

    # Total honesto: 8500 + 3200 + 1800 + 6500 = 20000 €
    dash = eng.get_savings_dashboard()
    assert dash["total_trucks_monitored"] == 4
    assert dash["silent_warnings_active"] == 4
    assert dash["estimated_savings_eur"] == 20000


def test_healthy_truck_zero_false_positives_and_24h_dedup(tmp_path: Path):
    eng = FleetDegradationEngine(store_path=tmp_path / "baselines.json")

    # Caminhão saudável não gera nenhum alerta nem € falso
    for t, v, s, inj in [(86.0, 27.9, 22.0, 0.3), (87.0, 27.8, 24.0, 0.4), (86.5, 27.9, 23.0, 0.3)]:
        res = eng.record_sample(
            "TRUCK-OK",
            {"coolant_temp_c": t, "battery_voltage_v": v, "dpf_soot_pct": s, "injector_max_corr_mg": inj},
        )
    assert res["silent_warnings"] == []
    assert eng.get_savings_dashboard()["estimated_savings_eur"] == 0

    # Deduplicação 24h: repetir alerta crítico 5x conta 12.000 € apenas 1 vez
    for _ in range(5):
        eng.record_critical_prevention("TRUCK-CRIT", plate="9999-ZZZ")
    assert eng.get_savings_dashboard()["estimated_savings_eur"] == 12000


def test_fastapi_sprint2_trend_sample_and_savings_dashboard_e2e():
    client = TestClient(app)
    r_bad = client.post("/api/fleet/teltonika/fmc650/trend-sample", json={"truck_id": "TRK-EMPTY"})
    assert r_bad.status_code == 400

    for t in (85.0, 86.0, 95.0, 98.0):
        r = client.post(
            "/api/fleet/teltonika/fmc650/trend-sample",
            json={"truck_id": "TRK-LEON-01", "coolant_temp_c": t, "truck_info": {"plate": "5678-MNP"}},
        )
        assert r.status_code == 200

    r_dash = client.get("/api/fleet/teltonika/fmc650/savings-dashboard")
    assert r_dash.status_code == 200
    d = r_dash.json()
    assert d["currency"] == "EUR"
    assert d["estimated_savings_eur"] >= 8500
    assert any(w["code"] == "COOLING_DRIFT" for w in d["active_warnings"])
