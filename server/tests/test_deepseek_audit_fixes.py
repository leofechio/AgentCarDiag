"""
test_deepseek_audit_fixes.py — Testes de Regressão para os 6 Achados Reais do DeepSeek V4.1 Flash Free
Prova que cada PoC identificado na auditoria independente está 100% mitigado.
"""

from __future__ import annotations

from concurrent.futures import ThreadPoolExecutor
from pathlib import Path
from fastapi.testclient import TestClient

from app.core.flight_recorder import AdaptiveFlightRecorder
from app.core.teltonika_fmc650 import decode_telltale_block
from app.main import app
from app.routers.reports import render_report_html
from app.security.honeypot_auth import create_session_token


def test_1_workshops_routes_require_admin_role():
    client = TestClient(app)

    # Sem autenticação -> 401
    r_noauth = client.post("/api/workshops/devices/produce", json={"quantity": 1})
    assert r_noauth.status_code == 401

    # Usuário comum (não admin) -> 403
    user_token = create_session_token("oficina_comum", "pasta_comum")
    r_user = client.post(
        "/api/workshops/devices/produce",
        json={"quantity": 1},
        headers={"Authorization": f"Bearer {user_token}"},
    )
    assert r_user.status_code == 403


def test_2_training_js_escapes_dynamic_html():
    js_path = Path(__file__).resolve().parents[1] / "app" / "static" / "training.js"
    txt = js_path.read_text(encoding="utf-8")
    assert "function esc(val)" in txt
    assert "${esc(f.session_id || f.file)}" in txt
    assert "${esc(r.file)}" in txt
    assert "${esc(c.title)}" in txt
    # Sem handlers inline onclick vulneráveis a quebra de string JS em atributo HTML
    assert "onclick=" not in txt
    assert "data-case-id=" in txt
    assert "data-measure-action=" in txt


def test_3_reports_html_escapes_stored_xss_payloads():
    xss_report = {
        "id": 'REP-<script>alert("id")</script>',
        "client_name": '<script>alert("xss")</script>',
        "plate": '<img src=x onerror=alert(1)>',
        "vehicle_model": '<b>VW</b>',
        "notes": '<svg onload=alert(2)>',
        "dtcs": [{"code": "<script>1</script>", "desc": "<img src=x onerror=1>"}],
        "readiness_data": {"dtcCount": '<img src=x onerror=alert(4)>', "monitors": []},
        "hv_battery_data": {
            "status": '<img src=x onerror=alert(5)>',
            "deltaVoltage": '<script>alert(6)</script>',
            "avgVoltage": '<svg onload=alert(7)>',
            "blocks": ['<svg onload=alert(3)>'],
        },
    }
    html_out = render_report_html(xss_report)
    assert '<script>alert("xss")</script>' not in html_out
    assert '<script>alert("id")</script>' not in html_out
    assert "<img src=x onerror=alert(1)>" not in html_out
    assert "<img src=x onerror=alert(4)>" not in html_out
    assert "<img src=x onerror=alert(5)>" not in html_out
    assert "<script>alert(6)</script>" not in html_out
    assert "<svg onload=alert(3)>" not in html_out
    assert "<svg onload=alert(2)>" not in html_out
    assert "&lt;script&gt;" in html_out


def test_4_flight_recorder_blocks_path_traversal(tmp_path: Path):
    rec = AdaptiveFlightRecorder(storage_dir=tmp_path)
    p = rec._safe_session_jsonl("../../../../tmp/pwn")
    assert p.parent == tmp_path.resolve()
    assert ".." not in p.name


def test_5_training_session_blocks_duplicate_submit():
    client = TestClient(app)
    r_start = client.post("/api/training/sessions", json={"case_id": "CASE_001"})
    sid = r_start.json()["session_id"]

    r1 = client.post(f"/api/training/sessions/{sid}/submit", json={"root_cause": "chute"})
    assert r1.status_code == 200

    # 2ª submissão na mesma sessão após ver o gabarito -> 409 Conflict!
    r2 = client.post(f"/api/training/sessions/{sid}/submit", json={"root_cause": "normal sem defeito"})
    assert r2.status_code == 409

    # Teste de corrida TOCTOU concorrente: 6 threads submetendo juntas -> apenas 1x 200 e 5x 409
    sid2 = client.post("/api/training/sessions", json={"case_id": "CASE_001"}).json()["session_id"]

    def _submit():
        return client.post(f"/api/training/sessions/{sid2}/submit", json={"root_cause": "normal"}).status_code

    with ThreadPoolExecutor(max_workers=6) as pool:
        codes = list(pool.map(lambda _: _submit(), range(6)))
    assert codes.count(200) == 1
    assert codes.count(409) == 5


def test_6_codec8e_malformed_returns_400_not_500_and_blocks_2_3_decoded():
    client = TestClient(app)
    # PoC exato do DeepSeek (pacote truncado de 40+ bytes -> deve retornar 400, NUNCA 500)
    malformed = "00000000000000288E010000000000000000000000000000000000000000000000000000000000000000000001"
    r = client.post("/api/fleet/teltonika/fmc650/parse-codec8e", json={"raw_hex": malformed})
    assert r.status_code == 400

    # PoC DeepSeek #2: valor não-numérico em AVL 10428/10349/10455 -> 400, NUNCA 500
    r_bad_io = client.post("/api/fleet/teltonika/fmc650/ingest-io", json={"io_elements": {"10428": "abc"}})
    assert r_bad_io.status_code == 400

    # Blocos 2 e 3 agora decodificados
    b2 = decode_telltale_block(2 << (2 * 3), 2)  # brake_pad_wear YELLOW
    b3 = decode_telltale_block(1 << (0 * 3), 3)  # tire_pressure_tpms RED
    assert any(x["lamp"] == "brake_pad_wear" and x["state"] == "YELLOW" for x in b2)
    assert any(x["lamp"] == "tire_pressure_tpms" and x["state"] == "RED" for x in b3)
