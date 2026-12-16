"""
test_knowledge_core_mission3.py — Integrity, Consistency & Query Tests for Automotive Knowledge Core
"""

from __future__ import annotations

import sys
import tempfile
import unittest
from pathlib import Path

SERVER_DIR = Path(__file__).resolve().parents[1]
REPO_ROOT = SERVER_DIR.parent
if str(SERVER_DIR) not in sys.path:
    sys.path.insert(0, str(SERVER_DIR))
if str(REPO_ROOT) not in sys.path:
    sys.path.insert(0, str(REPO_ROOT))


class TestAutomotiveKnowledgeCore(unittest.IsolatedAsyncioTestCase):
    @classmethod
    def setUpClass(cls) -> None:
        cls._tmpdir = tempfile.TemporaryDirectory()
        cls.db_path = Path(cls._tmpdir.name) / "test_knowledge_core.db"
        from app.core.knowledge_core import AutomotiveKnowledgeCore
        cls.kc = AutomotiveKnowledgeCore(db_path=cls.db_path, auto_migrate=True)

    @classmethod
    def tearDownClass(cls) -> None:
        cls._tmpdir.cleanup()

    def test_01_migration_counts_and_provenance(self):
        stats = self.kc.get_stats()
        self.assertGreaterEqual(stats["vehicles"], 20)
        self.assertGreaterEqual(stats["ecus"], 30)
        self.assertGreaterEqual(stats["protocols"], 10)
        self.assertGreaterEqual(stats["parameters"], 50)
        self.assertGreaterEqual(stats["dtcs"], 2000)
        self.assertGreaterEqual(stats["playbooks"], 5)
        self.assertGreaterEqual(stats["relations"], 10)

        # Every record must have valid validation_status
        from app.core.knowledge_core import VALID_STATES
        with self.kc._connect() as conn:
            for tbl in ("vehicles", "ecus", "protocols", "parameters", "dtcs", "playbooks", "relations"):
                bad = conn.execute(
                    f"SELECT COUNT(*) FROM {tbl} WHERE validation_status NOT IN ('VERIFIED','DOCUMENTED','EXPERIMENTAL','REJECTED')"
                ).fetchone()[0]
                self.assertEqual(bad, 0, f"Invalid validation_status in {tbl}")

    def test_02_structured_queries_vehicle_ecu_hw_ref_param(self):
        # By manufacturer & VIN WMI
        vw = self.kc.query_vehicles(manufacturer="Volkswagen", vin_wmi="WV2")
        self.assertGreaterEqual(vw["count"], 1)

        # By HW reference (Delphi DCM6.2V 04L906056AF)
        ecu_hw = self.kc.query_ecus(hw_ref="04L906056AF")
        self.assertGreaterEqual(ecu_hw["count"], 1)
        self.assertIn("DCM6.2V", ecu_hw["ecus"][0]["name"])

        # By DID / PID
        did = self.kc.query_parameters(identifier="2220BD")
        self.assertGreaterEqual(did["count"], 1)

        # By protocol (official vs OEM vs observed)
        protos = self.kc.query_protocols()
        cats = {p["category"] for p in protos["protocols"]}
        self.assertEqual(cats, {"OFFICIAL_STANDARD", "OEM_IMPLEMENTATION", "OBSERVED_BEHAVIOR"})

    def test_03_dtc_proven_vs_possible_and_cascade_graph(self):
        # P0016 has proven cause from CASE-003 and cascades to C12080/C12097
        p0016 = self.kc.query_dtc("P0016")
        self.assertTrue(p0016["found"])
        self.assertEqual(p0016["validation_status"], "VERIFIED")
        self.assertGreaterEqual(len(p0016["proven_causes"]), 1)

        cascades = self.kc.correlate_cascade(["P0016"])
        self.assertGreaterEqual(cascades["count"], 1)
        targets = {c["target_id"] for c in cascades["cascades"]}
        self.assertTrue("C12080" in targets or "C12097" in targets)

        # Cached second query must report _cache_hit=True
        p0016_cached = self.kc.query_dtc("P0016")
        self.assertTrue(p0016_cached["_cache_hit"])

    def test_04_fts5_search_and_playbooks(self):
        fts = self.kc.search_fts("DCM6.2V")
        self.assertGreaterEqual(fts["count"], 1)

        pb = self.kc.query_playbooks(dtc="P0171")
        self.assertEqual(pb["count"], 1)
        self.assertEqual(pb["playbooks"][0]["playbook_id"], "PB-P0171-STATIC-RAMP-35S")

    async def test_05_integration_with_fast_engine_diagnostic_engine_and_tools(self):
        from app.core.fast_execution import fast_engine
        from app.core.unified_tools import tool_registry

        res = fast_engine.lookup_knowledge(dtc="P0016")
        self.assertTrue(res["fast_path"])
        self.assertEqual(res["llm_calls"], 0)
        self.assertGreaterEqual(len(res["result"]["playbooks"]), 1)

        t_fts = await tool_registry.invoke("kc_search_fts", {"query": "Sprinter"})
        self.assertGreaterEqual(t_fts["count"], 1)

        t_cas = await tool_registry.invoke("kc_correlate_cascade", {"dtcs": ["B1C1E-13"]})
        self.assertGreaterEqual(t_cas["count"], 1)


if __name__ == "__main__":
    unittest.main()
