import contextlib
import io
import json
import pathlib
import sys
import tempfile
import unittest

sys.path.insert(0, str(pathlib.Path(__file__).resolve().parent.parent / "scripts"))
import ledger  # noqa: E402

NOON = "2026-11-27T12:00:00-05:00"


class LedgerTest(unittest.TestCase):
    def setUp(self):
        self.folder = tempfile.TemporaryDirectory()
        self.addCleanup(self.folder.cleanup)

    def run_ledger(self, *args, now=NOON):
        out, err = io.StringIO(), io.StringIO()
        with contextlib.redirect_stdout(out), contextlib.redirect_stderr(err):
            code = ledger.main(["--state-dir", self.folder.name, "--now", now, "--json", *args])
        return code, json.loads(out.getvalue()) if out.getvalue().strip() else None

    def test_unknown_instance_is_available(self):
        code, rows = self.run_ledger("status", "codex-personal")
        self.assertEqual(code, 0)
        self.assertEqual(rows, [{"instance": "codex-personal", "state": "available"}])

    def test_limit_with_reset_time_waits_until_then(self):
        _, row = self.run_ledger("limit", "codex", "--resets-at", "2026-11-27T18:40:00-05:00", "--window", "5h",
                                 "--source", "thread 12: usage limit reached")
        self.assertEqual(row["state"], "limited")
        self.assertEqual(row["waitMinutes"], 400)
        self.assertEqual(row["window"], "5h")
        _, rows = self.run_ledger("status", now="2026-11-27T18:39:00-05:00")
        self.assertEqual(rows[0]["state"], "limited")
        _, rows = self.run_ledger("status", now="2026-11-27T18:41:00-05:00")
        self.assertEqual(rows[0]["state"], "ready_to_probe")

    def test_reset_time_in_utc_is_compared_correctly(self):
        self.run_ledger("limit", "codex", "--resets-at", "2026-11-27T18:00:00Z")
        _, rows = self.run_ledger("status", now="2026-11-27T12:59:00-05:00")
        self.assertEqual(rows[0]["state"], "limited")
        _, rows = self.run_ledger("status", now="2026-11-27T13:01:00-05:00")
        self.assertEqual(rows[0]["state"], "ready_to_probe")

    def test_backoff_without_reset_time_grows(self):
        waits = []
        for _ in range(4):
            _, row = self.run_ledger("limit", "claude")
            waits.append(row["waitMinutes"])
        self.assertEqual(waits, [60, 120, 240, 1440])

    def test_weekly_window_starts_at_a_day(self):
        _, row = self.run_ledger("limit", "claude", "--window", "weekly")
        self.assertEqual(row["waitMinutes"], 24 * 60)

    def test_probe_is_refused_while_waiting(self):
        self.run_ledger("limit", "codex")
        code, _ = self.run_ledger("probe", "codex")
        self.assertEqual(code, 1)
        code, row = self.run_ledger("probe", "codex", now="2026-11-27T13:30:00-05:00")
        self.assertEqual((code, row["state"]), (0, "probing"))

    def test_failed_probe_doubles_the_wait_and_ok_resets(self):
        self.run_ledger("limit", "codex")
        self.run_ledger("probe", "codex", now="2026-11-27T13:30:00-05:00")
        _, row = self.run_ledger("limit", "codex", now="2026-11-27T13:31:00-05:00")
        self.assertEqual((row["failures"], row["waitMinutes"]), (2, 120))
        _, row = self.run_ledger("ok", "codex")
        self.assertEqual(row, {"instance": "codex", "state": "available"})
        _, row = self.run_ledger("limit", "codex")
        self.assertEqual(row["failures"], 1)

    def test_past_reset_time_falls_back_to_backoff(self):
        _, row = self.run_ledger("limit", "codex", "--resets-at", "2026-11-27T11:00:00-05:00")
        self.assertEqual(row["waitMinutes"], 60)
        self.assertNotIn("resetsAt", row)

    def test_broken_and_forget(self):
        _, row = self.run_ledger("broken", "grok", "--source", "not signed in")
        self.assertEqual(row["state"], "broken")
        self.run_ledger("forget", "grok")
        _, rows = self.run_ledger("status")
        self.assertEqual(rows, [])

    def test_source_is_truncated_and_file_is_valid_json(self):
        self.run_ledger("limit", "codex", "--source", "x" * 500)
        data = json.loads((pathlib.Path(self.folder.name) / "providers.json").read_text())
        self.assertEqual(len(data["instances"]["codex"]["source"]), 200)
        self.assertEqual(sorted(p.name for p in pathlib.Path(self.folder.name).iterdir()),
                         ["providers.json", "providers.json.lock"])


if __name__ == "__main__":
    unittest.main()
