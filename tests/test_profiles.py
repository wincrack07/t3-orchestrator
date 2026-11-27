import contextlib
import io
import json
import os
import pathlib
import sys
import tempfile
import unittest
from unittest import mock

sys.path.insert(0, str(pathlib.Path(__file__).resolve().parent.parent / "scripts"))
import profiles  # noqa: E402

MANIFEST = {"manifest": {"providers": {
    "claudeAgent": {"defaults": {"chat": "claude-opus-9"}, "models": [
        {"slug": "claude-opus-9", "name": "Claude Opus 9", "aliases": ["opus"], "status": "current"},
        {"slug": "claude-haiku-9", "name": "Claude Haiku 9", "status": "current"},
        {"slug": "claude-sonnet-8", "name": "Claude Sonnet 8", "status": "legacy"},
    ]},
    "antigravity": {"models": [
        {"slug": "gemini-9-xenon", "name": "Gemini 9 Xenon", "status": "current"},
        {"slug": "gemini-9-flash", "name": "Gemini 9 Flash", "status": "current"},
    ]},
    "codex": {"models": [{"slug": "gpt-9-sol", "name": "GPT-9 Sol", "status": "current"}]},
}}}
CODEX = {"identity": {"email": "someone@example.com"}, "models": [
    {"slug": "gpt-9-sol", "display_name": "GPT-9-Sol", "description": "Fast, go-to model for coding and everyday work.",
     "visibility": "list", "context_window": 500000, "supported_reasoning_levels": [{"effort": "low"}, {"effort": "high"}]},
    {"slug": "gpt-9-astra", "display_name": "GPT-9-Astra", "description": "Our most capable model for complex coding.", "visibility": "list"},
    {"slug": "gpt-9-luna", "display_name": "GPT-9-Luna", "description": "Fast and affordable model for easier tasks.", "visibility": "list"},
    {"slug": "gpt-8-astra", "display_name": "GPT-8-Astra", "description": "Previous generation model for complex coding.", "visibility": "list"},
    {"slug": "internal-review", "description": "Automatic approval review model.", "visibility": "hide"},
]}


class ProfilesTest(unittest.TestCase):
    def setUp(self):
        temp = tempfile.TemporaryDirectory()
        self.addCleanup(temp.cleanup)
        self.root = pathlib.Path(temp.name)
        # Keep the test away from the real ~/.codex and CODEX_HOME.
        env = mock.patch.dict(os.environ, {"HOME": temp.name})
        env.start()
        self.addCleanup(env.stop)
        os.environ.pop("CODEX_HOME", None)
        self.state = self.root / "state"
        (self.root / "codex").mkdir()
        (self.root / "manifest.json").write_text(json.dumps(MANIFEST))
        (self.root / "codex" / "models_cache.json").write_text(json.dumps(CODEX))
        (self.root / "codex" / "auth.json").write_text('{"token": "SECRET-TOKEN"}')
        (self.root / "settings.json").write_text(json.dumps({"providerInstances": {
            "codex-personal": {"driver": "codex", "config": {"homePath": str(self.root / "codex"), "apiKey": "SECRET-KEY"}},
            "claudeAgent": {"driver": "claudeAgent", "config": {"binaryPath": "/x"}},
        }}))

    def run_profiles(self, *args):
        out = io.StringIO()
        with contextlib.redirect_stdout(out), contextlib.redirect_stderr(io.StringIO()):
            code = profiles.main(["--state-dir", str(self.state), "--json", *args])
        text = out.getvalue().strip()
        return code, json.loads(text) if text else None

    def refresh(self, *extra):
        return self.run_profiles("refresh", "--manifest", str(self.root / "manifest.json"),
                                 "--settings", str(self.root / "settings.json"), *extra)

    def tiers(self, *args):
        _, rows = self.run_profiles("list", *args)
        return {row["model"]: row["tier"] for row in rows}

    def test_tiers_come_from_descriptions_and_names(self):
        _, summary = self.refresh()
        self.assertEqual(summary["codexHomesRead"], 1)
        self.assertEqual(summary["unclassified"], ["gemini-9-xenon"])
        self.assertEqual(self.tiers(), {
            "claude-opus-9": "top", "claude-haiku-9": "fast",
            "gemini-9-xenon": None, "gemini-9-flash": "fast",
            "gpt-9-sol": "mid", "gpt-9-astra": "top", "gpt-9-luna": "fast",
        })

    def test_old_and_hidden_models(self):
        self.refresh()
        everything = self.tiers("--all")
        self.assertEqual(everything["gpt-8-astra"], "top")
        self.assertEqual(everything["claude-sonnet-8"], "mid")
        self.assertNotIn("internal-review", everything)
        self.assertNotIn("gpt-8-astra", self.tiers())

    def test_a_fast_everyday_model_is_not_the_fast_tier(self):
        self.assertEqual(profiles.classify("Fast, go-to model for coding and everyday work.", "gpt-9-sol"), ("mid", "description"))

    def test_only_the_models_list_is_stored(self):
        self.refresh()
        saved = (self.state / "model-profiles.json").read_text()
        for secret in ("SECRET", "someone@example.com", "identity"):
            self.assertNotIn(secret, saved)

    def test_set_survives_refresh_and_shows_as_classified(self):
        self.refresh()
        self.run_profiles("set", "gemini-9-xenon", "--tier", "top", "--source", "https://example.com/models",
                          "--strengths", "long reasoning")
        _, summary = self.refresh()
        self.assertEqual((summary["manualKept"], summary["unclassified"]), (1, []))
        _, profile = self.run_profiles("show", "gemini-9-xenon")
        self.assertEqual((profile["tier"], profile["source"], profile["driver"]),
                         ("top", "manual: https://example.com/models", "antigravity"))
        _, summary = self.refresh("--force")
        self.assertEqual(summary["unclassified"], ["gemini-9-xenon"])

    def test_stale_flag_and_unknown_model(self):
        self.refresh()
        data = json.loads((self.state / "model-profiles.json").read_text())
        data["models"]["gpt-9-luna"]["verifiedAt"] = "2020-01-01T00:00:00+00:00"
        (self.state / "model-profiles.json").write_text(json.dumps(data))
        _, profile = self.run_profiles("show", "gpt-9-luna")
        self.assertIn("stale", profile["flags"])
        code, _ = self.run_profiles("show", "nope")
        self.assertEqual(code, 1)

    def test_missing_sources_do_not_crash(self):
        code, summary = self.run_profiles("refresh", "--manifest", str(self.root / "missing.json"),
                                          "--settings", str(self.root / "missing-settings.json"))
        self.assertEqual(code, 0)
        self.assertIn("models", summary)


if __name__ == "__main__":
    unittest.main()
