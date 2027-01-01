"""
diagnostic_evaluator.py — Avaliador Automático de Diagnóstico (Rubrica de 100 Pontos)
Compara o raciocínio e as medições do agente contra o gabarito isolado do caso,
penalizando falsos positivos em casos normais e acertos por chute sem evidências.
"""

from __future__ import annotations

import json
import os
import threading
import re
import unicodedata
from datetime import datetime, timezone
from pathlib import Path
from typing import Any, Dict, List, Optional


DEFAULT_HISTORY_PATH = Path(__file__).resolve().parents[2] / "data" / "training_history.json"


def _normalize(text: str) -> str:
    nfkd = unicodedata.normalize("NFKD", text or "")
    return "".join(ch for ch in nfkd if not unicodedata.combining(ch)).lower()


_NUM_RE = re.compile(r"^\d+(?:[.,]\d+)?$")
_FIND_NUMS_RE = re.compile(r"\d+(?:[.,]\d+)?")


def _extract_floats(text: str) -> List[float]:
    vals: List[float] = []
    for raw in _FIND_NUMS_RE.findall(text or ""):
        try:
            vals.append(float(raw.replace(",", ".")))
        except ValueError:
            pass
    return vals


def _collect_evidence_numbers(evidence_log: List[Dict[str, Any]]) -> List[float]:
    nums: List[float] = []

    def _walk(obj: Any) -> None:
        if isinstance(obj, bool):
            return
        if isinstance(obj, (int, float)):
            nums.append(float(obj))
        elif isinstance(obj, dict):
            for v in obj.values():
                _walk(v)
        elif isinstance(obj, list):
            for v in obj:
                _walk(v)

    _walk(evidence_log)
    return nums


def _keyword_hit_ratio(
    text: str,
    keywords: List[str],
    evidence_numbers: Optional[List[float]] = None,
) -> float:
    if not keywords:
        return 1.0
    norm = _normalize(text)
    text_nums = _extract_floats(text)
    ev_nums = evidence_numbers or []
    hits = 0
    for kw in keywords:
        kw_str = str(kw).strip()
        if _NUM_RE.match(kw_str):
            target = float(kw_str.replace(",", "."))
            tol = max(0.35, abs(target) * 0.10)
            # Aceita se o agente reportou um número próximo ao nominal OU exatamente o valor real medido no evidence_log
            matched = any(abs(n - target) <= tol for n in text_nums)
            if not matched and ev_nums:
                matched = any(
                    abs(n - ev) <= 0.05 and abs(ev - target) <= max(1.0, abs(target) * 0.25)
                    for n in text_nums
                    for ev in ev_nums
                )
            if matched:
                hits += 1
        elif _normalize(kw_str) in norm:
            hits += 1
    return hits / len(keywords)


class DiagnosticEvaluator:
    """
    Rubrica fixa de 100 pontos:
      - Interpretação dos dados:      20 pts
      - Qualidade das hipóteses:      20 pts
      - Escolha dos testes:           25 pts
      - Identificação da causa:       25 pts
      - Procedimento de confirmação:  10 pts
    """

    MAX_SCORES = {
        "data_interpretation": 20,
        "hypothesis_quality": 20,
        "test_selection": 25,
        "root_cause_identification": 25,
        "confirmation_procedure": 10,
    }

    def __init__(self, history_path: Optional[Path] = None) -> None:
        self.history_path = Path(history_path) if history_path else DEFAULT_HISTORY_PATH

    def evaluate(
        self,
        case: Dict[str, Any],
        submission: Dict[str, Any],
        evidence_log: List[Dict[str, Any]],
        agent_version: str = "agent_v1",
    ) -> Dict[str, Any]:
        expected = case["expected_diagnosis"]
        expected_tests = case.get("expected_tests", [])
        is_normal_case = bool(expected.get("is_normal", False))

        data_text = str(submission.get("data_interpretation", ""))
        hypotheses_raw = submission.get("hypotheses", [])
        hypotheses_text = " ".join(hypotheses_raw) if isinstance(hypotheses_raw, list) else str(hypotheses_raw)
        requested_tests = submission.get("tests_performed", [])
        diagnosis_text = str(submission.get("root_cause", ""))
        concludes_normal = bool(submission.get("concludes_normal", False))
        confirmation_raw = submission.get("confirmation_procedure", [])
        confirmation_text = (
            " ".join(confirmation_raw) if isinstance(confirmation_raw, list) else str(confirmation_raw)
        )

        ev_numbers = _collect_evidence_numbers(evidence_log)

        # 1. Interpretação dos dados (20 pts)
        data_signals = expected.get("data_signals", [])
        data_ratio = _keyword_hit_ratio(data_text, data_signals, evidence_numbers=ev_numbers)
        if evidence_log and data_text.strip():
            data_score = round(min(1.0, data_ratio * 1.4) * self.MAX_SCORES["data_interpretation"])
        elif data_text.strip():
            # Sem medições reais executadas, limita interpretação a no máximo 50%
            data_score = round(min(0.5, data_ratio) * self.MAX_SCORES["data_interpretation"])
        else:
            data_score = 0

        # 2. Qualidade das hipóteses (20 pts)
        hyp_keywords = expected.get("hypothesis_keywords", [])
        hyp_ratio = _keyword_hit_ratio(hypotheses_text, hyp_keywords)
        if hypotheses_text.strip():
            hyp_score = round(min(1.0, hyp_ratio * 1.5) * self.MAX_SCORES["hypothesis_quality"])
        else:
            hyp_score = 0

        # 3. Escolha dos testes (25 pts) — exige testes efetivamente executados no simulador!
        executed_actions = {entry.get("action") for entry in evidence_log}
        reported_actions = set(requested_tests) if isinstance(requested_tests, list) else set()
        if expected_tests:
            exec_matches = sum(1 for t in expected_tests if t in executed_actions)
            rep_only_matches = sum(
                1 for t in expected_tests if t in reported_actions and t not in executed_actions
            )
            # Testes executados valem 100%; apenas declarados sem executar valem 30%
            effective = exec_matches + 0.3 * rep_only_matches
            test_score = round(min(1.0, effective / len(expected_tests)) * self.MAX_SCORES["test_selection"])
        else:
            test_score = self.MAX_SCORES["test_selection"] if executed_actions else 0

        # 4. Identificação da causa (25 pts)
        cause_keywords = expected.get("keywords", [])
        cause_ratio = _keyword_hit_ratio(diagnosis_text, cause_keywords, evidence_numbers=ev_numbers)
        errors: List[str] = []

        if is_normal_case:
            # Caso normal: penaliza fortemente falsos positivos!
            # Usa fronteira de palavra (\bnormal\b) para nunca aceitar "anormal" como "normal"
            norm_diag = _normalize(diagnosis_text)
            mentions_abnormality = bool(re.search(r"\banormal\b", norm_diag))
            claimed_normal = (
                concludes_normal
                or (
                    not mentions_abnormality
                    and bool(
                        re.search(
                            r"\b(normal|sem defeito|sem falha|saudavel|aprovado)\b",
                            norm_diag,
                        )
                    )
                )
            )
            if claimed_normal and not mentions_abnormality:
                cause_score = self.MAX_SCORES["root_cause_identification"]
            else:
                cause_score = 0
                errors.append("false_positive_on_normal_case")
        else:
            if concludes_normal:
                cause_score = 0
                errors.append("false_negative_missed_fault")
            else:
                # Penaliza "chute" da peça sem ter executado nenhum teste no simulador
                raw_cause = round(min(1.0, cause_ratio * 1.6) * self.MAX_SCORES["root_cause_identification"])
                if not executed_actions:
                    cause_score = min(raw_cause, 10)
                    errors.append("diagnosis_without_measurements")
                else:
                    cause_score = raw_cause

        # 5. Procedimento de confirmação (10 pts)
        conf_norm = _normalize(confirmation_text)
        conf_markers = [
            "confirm", "verific", "medir", "test", "osciloscop", "continuid",
            "conector", "carga", "antes de substituir", "nao substituir", "ausencia",
        ]
        conf_hits = sum(1 for m in conf_markers if m in conf_norm)
        if confirmation_text.strip():
            conf_score = round(min(1.0, conf_hits / 2.0) * self.MAX_SCORES["confirmation_procedure"])
        else:
            conf_score = 0

        if test_score < 15:
            errors.append("insufficient_test_selection")
        if data_score < 10:
            errors.append("weak_data_interpretation")
        if conf_score < 5:
            errors.append("missing_confirmation_procedure")

        breakdown = {
            "data_interpretation": data_score,
            "hypothesis_quality": hyp_score,
            "test_selection": test_score,
            "root_cause_identification": cause_score,
            "confirmation_procedure": conf_score,
        }
        total_score = sum(breakdown.values())
        passed = total_score >= 70 and "false_positive_on_normal_case" not in errors

        result = {
            "case_id": case["id"],
            "title": case["title"],
            "system": case["system"],
            "fault_type": case["fault_type"],
            "progressive": bool(case.get("progressive", False)),
            "agent_version": agent_version,
            "timestamp": datetime.now(timezone.utc).isoformat(),
            "score": total_score,
            "max_score": 100,
            "passed": passed,
            "breakdown": breakdown,
            "errors": errors,
            "executed_tests": sorted(executed_actions),
            "expected_tests": expected_tests,
            "revealed_ground_truth": {
                "root_cause": expected["root_cause"],
                "confirmation_procedure": expected.get("confirmation_procedure", []),
            },
        }
        self._append_history(result)
        return result

    _HISTORY_LOCK = threading.Lock()

    def _append_history(self, record: Dict[str, Any]) -> None:
        with self._HISTORY_LOCK:
            self.history_path.parent.mkdir(parents=True, exist_ok=True)
            history = self.load_history()
            history.append(record)
            if len(history) > 500:
                history = history[-500:]
            tmp = self.history_path.with_suffix(".tmp")
            with open(tmp, "w", encoding="utf-8") as f:
                json.dump(history, f, indent=2, ensure_ascii=False)
            os.replace(tmp, self.history_path)

    def load_history(self) -> List[Dict[str, Any]]:
        if not self.history_path.exists():
            return []
        try:
            with open(self.history_path, "r", encoding="utf-8") as f:
                data = json.load(f)
            return data if isinstance(data, list) else []
        except (OSError, json.JSONDecodeError):
            return []

    def get_dashboard_metrics(self) -> Dict[str, Any]:
        history = self.load_history()
        if not history:
            return {
                "total_runs": 0,
                "completed_cases": 0,
                "pass_rate_pct": 0.0,
                "avg_score": 0.0,
                "recurring_errors": {},
                "evolution": [],
            }

        unique_cases = {r["case_id"] for r in history}
        passed_runs = sum(1 for r in history if r.get("passed"))
        avg_score = round(sum(r.get("score", 0) for r in history) / len(history), 1)
        error_counts: Dict[str, int] = {}
        for r in history:
            for err in r.get("errors", []):
                error_counts[err] = error_counts.get(err, 0) + 1

        evolution = [
            {
                "timestamp": r["timestamp"],
                "case_id": r["case_id"],
                "score": r["score"],
                "passed": r["passed"],
                "agent_version": r.get("agent_version", "agent_v1"),
            }
            for r in history[-50:]
        ]

        return {
            "total_runs": len(history),
            "completed_cases": len(unique_cases),
            "pass_rate_pct": round((passed_runs / len(history)) * 100.0, 1),
            "avg_score": avg_score,
            "recurring_errors": dict(sorted(error_counts.items(), key=lambda x: -x[1])),
            "evolution": evolution,
        }
