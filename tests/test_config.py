"""Tests for app.config."""

from __future__ import annotations

import os
import tempfile
import unittest
from pathlib import Path
from unittest import mock

from app.config import load_config


class ConfigTests(unittest.TestCase):
    def test_defaults_in_fake_mode(self) -> None:
        with mock.patch.dict(os.environ, {}, clear=True):
            cfg = load_config(env_file=None)
        self.assertEqual(cfg.mode, "fake")
        self.assertEqual(cfg.poll_interval_seconds, 45)
        self.assertFalse(cfg.debug)

    def test_invalid_mode_raises(self) -> None:
        with mock.patch.dict(os.environ, {"MODE": "bogus"}, clear=True):
            with self.assertRaises(ValueError):
                load_config(env_file=None)

    def test_parses_allowed_senders_and_dotenv(self) -> None:
        with tempfile.TemporaryDirectory() as tmpdir:
            env_path = Path(tmpdir) / ".env"
            env_path.write_text(
                'MODE=fake\nALLOWED_SENDERS="Alice@Example.com, bob@test.org"\nDEBUG=true\n',
                encoding="utf-8",
            )
            with mock.patch.dict(os.environ, {}, clear=True):
                cfg = load_config(env_file=env_path)
        self.assertEqual(cfg.allowed_senders, ("alice@example.com", "bob@test.org"))
        self.assertTrue(cfg.debug)


if __name__ == "__main__":
    unittest.main()
