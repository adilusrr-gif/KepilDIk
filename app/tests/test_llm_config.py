import json
import os
from pathlib import Path
import sys
import tempfile
import unittest
from unittest.mock import patch

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
import llm_config as config


class ServerKeyConfig(unittest.TestCase):
    def setUp(self):
        directory = tempfile.TemporaryDirectory()
        self.addCleanup(directory.cleanup)
        self.profile = Path(directory.name) / "HackathonAgreement" / "llm.json"
        # Keep OS variables needed by native Windows functions. Never load the real user profile.
        isolated = {"LOCALAPPDATA": directory.name}
        for var in ("SystemRoot", "WINDIR", "TEMP", "TMP"):
            if os.environ.get(var):
                isolated[var] = os.environ[var]
        self.enterContext(patch.dict(os.environ, isolated, clear=True))

    def test_environment_provider_is_explicit_with_multiple_keys(self):
        os.environ.update(OPENAI_API_KEY="unit-open-key", ANTHROPIC_API_KEY="unit-anth-key")
        with self.assertRaisesRegex(config.ConfigError, "AI_PROVIDER"):
            config.resolve_config()
        os.environ["AI_PROVIDER"] = "anthropic"
        selected = config.resolve_config()
        self.assertEqual((selected.provider, selected.api_key), ("anthropic", "unit-anth-key"))
        self.assertNotIn("unit-anth-key", repr(selected))
        os.environ["AI_PROVIDER"] = "gemini"
        with self.assertRaisesRegex(config.ConfigError, "GEMINI_API_KEY"):
            config.resolve_config()

    def test_auto_selects_unique_environment_key_and_model(self):
        os.environ.update(GEMINI_API_KEY="unit-gem-key", AI_MODEL="demo-model")
        selected = config.resolve_config()
        self.assertEqual((selected.provider, selected.model), ("gemini", "demo-model"))
        os.environ["GEMINI_API_KEY"] = "invalid\nheader"
        with self.assertRaises(config.ConfigError) as failure:
            config.resolve_config()
        self.assertNotIn("header", str(failure.exception))

    @unittest.skipUnless(os.name == "nt", "Windows user profile uses DPAPI")
    def test_protected_profile_rotation_and_provider_isolation(self):
        first_key = "unit-test-initial-value"
        second_key = "unit-test-updated-value"
        config.save_profile("openai", "test-model", first_key)
        self.assertNotIn(first_key, self.profile.read_text())
        self.assertEqual(config.resolve_config().api_key, first_key)
        config.save_profile("openai", "test-model", second_key)
        self.assertEqual(config.resolve_config().api_key, second_key)
        os.environ["AI_PROVIDER"] = "anthropic"
        with self.assertRaisesRegex(config.ConfigError, "ANTHROPIC_API_KEY"):
            config.resolve_config()
        # Even a hand edit cannot decrypt a different provider's key as the selected one.
        profile = json.loads(self.profile.read_text())
        profile["provider"] = "anthropic"
        self.profile.write_text(json.dumps(profile))
        with self.assertRaises(config.ConfigError):
            config.resolve_config()

    def test_missing_configuration_is_reported_without_credentials(self):
        with self.assertRaisesRegex(config.ConfigError, "ключ"):
            config.resolve_config()
