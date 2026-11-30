from __future__ import annotations

import tempfile
import unittest
from pathlib import Path

from ds_agent.config import Settings
from ds_agent.presets.manager import PresetManager


ROOT = Path(__file__).resolve().parents[1]


class ConfigAndPresetTests(unittest.TestCase):
    def test_dotenv_is_loaded_without_exposing_key(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            dotenv = root / ".env"
            dotenv.write_text(
                "DEEPSEEK_API_KEY='secret'\n"
                "DEEPSEEK_MODEL=deepseek-chat\n"
                "SEARCH_PROVIDER=duckduckgo\n",
                encoding="utf-8",
            )
            settings = Settings.from_env(env={}, dotenv_path=dotenv, project_root=root)
        self.assertEqual(settings.api_key, "secret")
        self.assertNotIn("secret", repr(settings))
        self.assertEqual(settings.search_provider, "duckduckgo")

    def test_external_preset_is_discovered_and_explicitly_activated(self) -> None:
        settings = Settings(
            presets=("research", "sample"),
            plugin_dirs=(ROOT / "tests" / "fixtures",),
        )
        manager = PresetManager(settings)
        registry, prompt = manager.build()
        self.assertEqual(manager.active_names, ("research", "sample"))
        self.assertIn("echo", registry.names())
        self.assertIn("Echo mode is active", prompt)
        self.assertTrue(any(info.name == "sample" for info in manager.available()))


if __name__ == "__main__":
    unittest.main()
