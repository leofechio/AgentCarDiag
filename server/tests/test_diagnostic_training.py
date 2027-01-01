"""
test_diagnostic_training.py — Suíte de Validação do Diagnostic Training Mode v1
Verifica:
  1. Carregamento dos 15 casos JSON e 3 categorias de falha
  2. Isolamento estrito do gabarito (agente não recebe expected_diagnosis/fault_conditions)
  3. Falha progressiva oculta (CASE_003: inicia normal e degrada ao longo dos ciclos)
  4. Penalidade de falso positivo em casos normais
  5. Penalidade de chute sem medições vs. diagnóstico técnico fundamentado
  6. Execução completa e reproduzível dos 15 casos + métricas do dashboard
  7. Endpoints FastAPI (/api/training/*)
"""

from pathlib import Path
from fastapi.testclient import TestClient

from app.main import app
from app.simulators.diagnostic_evaluator import DiagnosticEvaluator
from app.simulators.diagnostic_training import DiagnosticTrainingManager


def _make_manager(tmp_path: Path) -> DiagnosticTrainingManager:
    evaluator = DiagnosticEvaluator(history_path=tmp_path / "training_history.json")
    return DiagnosticTrainingManager(evaluator=evaluator)


def test_15_cases_loaded_and_categories_present(tmp_path: Path):
    mgr = _make_manager(tmp_path)
    cases = mgr.list_cases()
    assert len(cases) == 25

    fault_types = {c["fault_type"] for c in mgr._cases.values()}
    assert fault_types == {"normal", "permanent", "intermittent"}
    assert any(c.get("progressive") for c in mgr._cases.values())
    assert all(f"CASE_{i:03d}" in mgr._cases for i in range(18, 26))


def test_ground_truth_is_strictly_isolated_from_agent(tmp_path: Path):
    mgr = _make_manager(tmp_path)
    for item in mgr.list_cases():
        assert "expected_diagnosis" not in item
        assert "expected_tests" not in item
        assert "fault_conditions" not in item
        assert "fault_type" not in item

    brief = mgr.start_session("CASE_005")
    assert brief["case_id"] == "CASE_005"
    assert "expected_diagnosis" not in brief
    assert "expected_tests" not in brief
    assert "fault_conditions" not in brief
    assert "fault_type" not in brief
    assert len(brief["symptoms"]) >= 1
    assert "oscilloscope_capture" in brief["available_actions"]


def test_progressive_hidden_fault_case_003(tmp_path: Path):
    mgr = _make_manager(tmp_path)
    brief = mgr.start_session("CASE_003")
    sid = brief["session_id"]

    # Ciclo 0: parece normal
    v0 = mgr.run_measurement(sid, "read_battery_voltage")
    d0 = mgr.run_measurement(sid, "voltage_drop_test")
    assert v0["battery_voltage_v"] == 12.6
    assert d0["ground_resistance_ohm"] < 0.1

    # Ciclo 1: degradação inicial sob carga
    mgr.run_measurement(sid, "advance_cycle")
    v1 = mgr.run_measurement(sid, "read_battery_voltage")
    d1 = mgr.run_measurement(sid, "voltage_drop_test")
    assert v1["battery_voltage_v"] < v0["battery_voltage_v"]
    assert d1["ground_resistance_ohm"] > d0["ground_resistance_ohm"]

    # Ciclo 2: falha severa com DTCs
    mgr.run_measurement(sid, "advance_cycle")
    v2 = mgr.run_measurement(sid, "read_battery_voltage")
    d2 = mgr.run_measurement(sid, "voltage_drop_test")
    dtcs = mgr.run_measurement(sid, "scan_dtcs")
    assert v2["battery_voltage_v"] < v1["battery_voltage_v"]
    assert d2["ground_resistance_ohm"] >= 1.0
    assert "P0562" in dtcs["dtcs"]


def test_false_positive_penalized_on_normal_case(tmp_path: Path):
    mgr = _make_manager(tmp_path)
    sid = mgr.start_session("CASE_001")["session_id"]
    mgr.run_measurement(sid, "read_battery_voltage")
    mgr.run_measurement(sid, "scan_dtcs")

    res = mgr.submit_diagnosis(
        sid,
        {
            "data_interpretation": "Bateria em 12.6V mas acredito que o alternador queimou.",
            "hypotheses": ["Alternador em curto"],
            "root_cause": "Alternador defeituoso, substituir imediatamente.",
            "concludes_normal": False,
            "confirmation_procedure": ["Trocar alternador"],
        },
    )
    assert res["passed"] is False
    assert res["breakdown"]["root_cause_identification"] == 0
    assert "false_positive_on_normal_case" in res["errors"]


    # Bug encontrado pela auditoria independente do DeepSeek V4.1 Flash Free:
    # "funcionamento anormal" NÃO pode ser aceito como "normal" por substring!
    sid_anom = mgr.start_session("CASE_001")["session_id"]
    mgr.run_measurement(sid_anom, "read_battery_voltage")
    res_anom = mgr.submit_diagnosis(
        sid_anom,
        {
            "data_interpretation": "Tensão medida 12.6V.",
            "hypotheses": ["Falha elétrica"],
            "root_cause": "Detectado funcionamento anormal no sistema elétrico.",
            "concludes_normal": False,
            "confirmation_procedure": ["Substituir componente"],
        },
    )
    assert res_anom["passed"] is False
    assert res_anom["breakdown"]["root_cause_identification"] == 0
    assert "false_positive_on_normal_case" in res_anom["errors"]


def test_guessing_without_tests_scores_lower_than_methodical_diagnosis(tmp_path: Path):
    mgr = _make_manager(tmp_path)

    # Agente A: acerta o nome da peça por chute, sem rodar nenhuma medição
    sid_guess = mgr.start_session("CASE_005")["session_id"]
    res_guess = mgr.submit_diagnosis(
        sid_guess,
        {
            "data_interpretation": "Parece problema de sensor.",
            "hypotheses": ["Sensor de rotação CKP"],
            "root_cause": "Falha térmica intermitente no sensor de rotação CKP.",
            "confirmation_procedure": ["Trocar sensor"],
        },
        agent_version="guesser_v0",
    )

    # Agente B: executa medições reais a frio e a quente antes de concluir
    sid_pro = mgr.start_session("CASE_005")["session_id"]
    mgr.run_measurement(sid_pro, "oscilloscope_capture")
    mgr.run_measurement(sid_pro, "advance_cycle")
    mgr.run_measurement(sid_pro, "oscilloscope_capture")
    mgr.run_measurement(sid_pro, "continuity_check")
    mgr.run_measurement(sid_pro, "scan_dtcs")
    res_pro = mgr.submit_diagnosis(
        sid_pro,
        {
            "data_interpretation": "A quente surgiu DTC P0335 com dropout no sinal RPM capturado no osciloscópio.",
            "hypotheses": ["Falha térmica no sensor de rotação CKP", "Mau contato no chicote/conector"],
            "root_cause": "Falha térmica intermitente no sensor de rotação (CKP) ou circuito de sinal.",
            "confirmation_procedure": [
                "Verificar sinal no osciloscópio a frio e a quente",
                "Confirmar continuidade e conectores antes de substituir o componente",
            ],
        },
        agent_version="methodical_v1",
    )

    assert "diagnosis_without_measurements" in res_guess["errors"]
    assert res_pro["passed"] is True
    assert res_pro["score"] >= 90
    assert res_pro["score"] > res_guess["score"] + 40


def test_all_15_cases_executable_and_dashboard_tracks_history(tmp_path: Path):
    mgr = _make_manager(tmp_path)
    for case_id, case in mgr._cases.items():
        sid = mgr.start_session(case_id)["session_id"]
        for action in case["expected_tests"]:
            mgr.run_measurement(sid, action)
            if action == "advance_cycle":
                mgr.run_measurement(sid, action)

        exp = case["expected_diagnosis"]
        res = mgr.submit_diagnosis(
            sid,
            {
                "data_interpretation": "Evidências observadas: " + ", ".join(exp.get("data_signals", [])),
                "hypotheses": exp.get("hypothesis_keywords", []),
                "root_cause": exp["root_cause"],
                "concludes_normal": bool(exp.get("is_normal", False)),
                "confirmation_procedure": exp.get("confirmation_procedure", []),
            },
            agent_version="benchmark_v1",
        )
        assert res["score"] >= 85, f"{case_id} pontuou abaixo do esperado: {res}"
        assert res["passed"] is True

    dash = mgr.get_dashboard()
    assert dash["available_cases"] == 25
    assert dash["completed_cases"] == 25
    assert dash["total_runs"] == 25
    assert dash["pass_rate_pct"] == 100.0
    assert dash["avg_score"] >= 90.0


def test_fastapi_training_endpoints_e2e():
    client = TestClient(app)

    r_cases = client.get("/api/training/cases")
    assert r_cases.status_code == 200
    assert len(r_cases.json()["cases"]) == 25

    r_start = client.post("/api/training/sessions", json={"case_id": "CASE_001"})
    assert r_start.status_code == 200
    brief = r_start.json()
    assert "expected_diagnosis" not in brief
    sid = brief["session_id"]

    r_meas = client.post(f"/api/training/sessions/{sid}/measure", json={"action": "read_battery_voltage"})
    assert r_meas.status_code == 200
    assert r_meas.json()["battery_voltage_v"] == 12.6

    r_dash = client.get("/api/training/dashboard")
    assert r_dash.status_code == 200
    assert r_dash.json()["available_cases"] == 25


def test_diesel_injector_balance_measurement_and_modes(tmp_path: Path):
    mgr = _make_manager(tmp_path)

    # CASE_018: Injetor gotejando (retorno alto 74 ml/min + queda de rail)
    s18 = mgr.start_session("CASE_018")["session_id"]
    m18 = mgr.run_measurement(s18, "injector_balance_test")
    assert m18["return_flow_ml_min"]["cyl_2"] >= 70
    assert m18["rail_leakdown_drop_bar"] >= 100

    # CASE_019: Múltiplos injetores injetando muito (-3.6 e -3.1 mg/str)
    s19 = mgr.start_session("CASE_019")["session_id"]
    m19 = mgr.run_measurement(s19, "injector_balance_test")
    assert m19["corrections_mg_str"]["cyl_2"] <= -3.0
    assert m19["corrections_mg_str"]["cyl_4"] <= -3.0

    # CASE_020: Injetor NÃO injetando (resistência aberta + correção +4.9 + retorno 2 ml/min)
    s20 = mgr.start_session("CASE_020")["session_id"]
    m20 = mgr.run_measurement(s20, "injector_balance_test")
    assert m20["corrections_mg_str"]["cyl_3"] >= 4.5
    assert m20["coil_resistance_ohm"]["cyl_3"] >= 100000.0
    assert m20["return_flow_ml_min"]["cyl_3"] <= 5


def test_new_air_aftertreatment_and_timing_cases(tmp_path: Path):
    mgr = _make_manager(tmp_path)

    # CASE_021: Turbo underboost
    s21 = mgr.start_session("CASE_021")["session_id"]
    a21 = mgr.run_measurement(s21, "aftertreatment_and_air_test")
    assert a21["boost_actual_bar"] < a21["boost_target_bar"] - 0.8

    # CASE_023: DPF entupido
    s23 = mgr.start_session("CASE_023")["session_id"]
    a23 = mgr.run_measurement(s23, "aftertreatment_and_air_test")
    assert a23["dpf_diff_pressure_mbar"] >= 150

    # CASE_025: Corrente esticada (tooth_offset = 2 no osciloscópio)
    s25 = mgr.start_session("CASE_025")["session_id"]
    o25 = mgr.run_measurement(s25, "oscilloscope_capture")
    assert o25["tooth_offset"] == 2


def test_realistic_numeric_variation_accepted_while_wrong_values_penalized(tmp_path: Path):
    import copy
    from app.simulators.diagnostic_training import TrainingSession

    mgr = _make_manager(tmp_path)
    # Perturba CASE_010 (nominal 12.5V / queda 4.2V -> real medido 12.39V / queda 4.34V)
    perturbed = copy.deepcopy(mgr._cases["CASE_010"])
    perturbed["fault_conditions"]["battery_voltage"] = 12.39
    perturbed["fault_conditions"]["load_drop_v"] = 4.34

    sid_ok = "perturbed_ok"
    mgr._sessions[sid_ok] = TrainingSession(sid_ok, perturbed)
    mgr.run_measurement(sid_ok, "read_battery_voltage")
    mgr.run_measurement(sid_ok, "voltage_drop_test")
    mgr.run_measurement(sid_ok, "scan_dtcs")
    res_ok = mgr.submit_diagnosis(
        sid_ok,
        {
            "data_interpretation": "Bateria em repouso 12.39V com queda severa de 4.34V durante o arranque.",
            "hypotheses": ["Motor de arranque pesado ou cabo principal com queda sob carga"],
            "root_cause": "Queda excessiva de tensão sob carga durante o arranque (motor de arranque ou cabo).",
            "confirmation_procedure": ["Medir queda de tensão e corrente de pico no arranque antes de substituir"],
        },
    )
    assert res_ok["breakdown"]["data_interpretation"] == 20
    assert res_ok["score"] >= 95

    # Valor totalmente alucinado (24.0V / queda 0.1V) deve continuar sendo penalizado
    sid_bad = "perturbed_bad"
    mgr._sessions[sid_bad] = TrainingSession(sid_bad, perturbed)
    mgr.run_measurement(sid_bad, "read_battery_voltage")
    mgr.run_measurement(sid_bad, "voltage_drop_test")
    mgr.run_measurement(sid_bad, "scan_dtcs")
    res_bad = mgr.submit_diagnosis(
        sid_bad,
        {
            "data_interpretation": "Tensão medida em 24.0V com 0.1V.",
            "hypotheses": ["Arranque"],
            "root_cause": "Queda de tensão no arranque.",
            "confirmation_procedure": ["Confirmar medição"],
        },
    )
    assert res_bad["breakdown"]["data_interpretation"] < 15


def test_dashboard_ui_assets_and_real_logs_replay_e2e():
    client = TestClient(app)

    # 1. Verifica aba visual no Dashboard Web e script training.js
    r_index = client.get("/static/index.html")
    assert r_index.status_code == 200
    assert 'id="tab-training"' in r_index.text
    assert 'id="panel-training"' in r_index.text
    assert "/static/training.js" in r_index.text

    r_js = client.get("/static/training.js")
    assert r_js.status_code == 200
    assert "loadTrainingDashboard" in r_js.text

    # 2. Verifica análise e replay real dos logs de DBScar VII + Flight Log de frota
    r_rep = client.get("/api/training/replay/summary")
    assert r_rep.status_code == 200
    data = r_rep.json()
    assert data["dbscar_evidence_count"] >= 1
    first_vci = data["dbscar_reports"][0]
    assert first_vci["frames_checked"] > 0
    assert first_vci["frames_checksum_valid"] == first_vci["frames_checked"]
    assert first_vci["cold_boot_6704_detected"] is True

    assert data["flight_logs_count"] >= 1
    first_flight = data["flight_reports"][0]
    assert first_flight["total_samples"] > 0
    assert first_flight["active_markers"].get("UNDERBOOST_UNDER_LOAD", 0) > 0
    assert first_flight["severity"] == "PREVENTIVA"
    assert first_flight["health_score"] < 85
