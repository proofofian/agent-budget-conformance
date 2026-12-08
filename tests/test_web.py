import json
import tempfile
import unittest
from pathlib import Path

from budgetcheck.adapters.mock import FullMockWallet
from budgetcheck.runner import run_suite
from budgetcheck.scenarios import default_suite
from budgetcheck.web.server import Runs, host_allowed, meta


class MetaTests(unittest.TestCase):
    def test_describes_every_scenario_and_field(self):
        m = meta()
        self.assertEqual(len(m["scenarios"]), len(default_suite()))
        self.assertEqual(len(m["fields"]), 8)
        field_ids = {f["id"] for f in m["fields"]}
        for s in m["scenarios"]:
            self.assertTrue(s["attempts"])
            for rule in s["rules"]:
                self.assertIn(rule["field"], field_ids)

    def test_plain_language(self):
        by_id = {s["id"]: s for s in meta()["scenarios"]}
        self.assertIn("At most 20,000 sats per day", [r["text"] for r in by_id["c_cum-01"]["rules"]])
        self.assertEqual(by_id["W-02"]["attempts"][0]["when"], "start − 1 day")
        self.assertEqual(by_id["M-01"]["attempts"][0]["payee"], "Stranger")


class GuardTests(unittest.TestCase):
    def test_only_own_host(self):
        self.assertTrue(host_allowed("127.0.0.1:8765", 8765))
        self.assertTrue(host_allowed("localhost:8765", 8765))
        self.assertFalse(host_allowed("evil.example:8765", 8765))
        self.assertFalse(host_allowed(None, 8765))


class RunTests(unittest.TestCase):
    def test_callbacks_report_each_scenario(self):
        started, finished = [], []
        results = run_suite(FullMockWallet(), default_suite(), started.append, finished.append)
        self.assertEqual(len(started), len(results))
        self.assertEqual(finished, results)

    def test_run_is_saved_per_adapter(self):
        with tempfile.TemporaryDirectory() as d:
            store = Path(d) / "latest.json"
            runs = Runs(store)
            job = runs.start("mock-full", wait=True)
            self.assertEqual(job.state, "done")
            saved = json.loads(store.read_text(encoding="utf-8"))
            self.assertEqual({r["status"] for r in saved["mock-full"]["results"]}, {"pass"})

    def test_unknown_adapter_rejected(self):
        with self.assertRaises(KeyError):
            Runs(Path(tempfile.gettempdir()) / "unused.json").start("no-such-wallet")


if __name__ == "__main__":
    unittest.main()
