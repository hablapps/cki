#!/usr/bin/env python3
"""Offline tests for the profiles file creation script."""

import contextlib
import io
import os
import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch

import configure
import ckiopts


class ConfigureTests(unittest.TestCase):
    def setUp(self):
        directory = tempfile.TemporaryDirectory()
        self.addCleanup(directory.cleanup)
        self.path = Path(directory.name) / "new" / "profiles.json"
        self.environ = {"CKI_PROFILES": str(self.path)}

    def run_script(self, *answers):
        """Answer the prompts in order; running out of answers is an EOF."""
        out, err = io.StringIO(), io.StringIO()
        with patch.dict(os.environ, self.environ), patch("builtins.input", side_effect=[*answers, EOFError]), \
                contextlib.redirect_stdout(out), contextlib.redirect_stderr(err):
            code = configure.main()
        return code, out.getvalue(), err.getvalue()

    def test_first_profile_is_the_default(self):
        code, out, _ = self.run_script(
            "Prod", "https://kx.example.com/", "s",
            "dev", "https://kx.dev.example.com", "",
        )
        self.assertEqual(code, 0)
        self.assertIn("Perfil predeterminado: prod", out)
        default, profiles = ckiopts.load_profiles(self.environ)
        self.assertEqual(default, "prod")
        self.assertEqual(profiles, {
            "prod": ckiopts.Profile("prod", "https://kx.example.com", "insights", "insights-app"),
            "dev": ckiopts.Profile("dev", "https://kx.dev.example.com", "insights", "insights-app"),
        })

    def test_invalid_answers_are_asked_again(self):
        code, out, _ = self.run_script(
            "", "default", "dev", "", "http://kx.example.com", "https://kx.example.com", "s",
            "DEV", "prod", "https://kx.example.com", "n",
        )
        self.assertEqual(code, 0)
        for message in ("nombre no válido", "origen HTTPS", "ya hay un perfil"):
            self.assertIn(message, out)
        self.assertEqual(list(ckiopts.load_profiles(self.environ)[1]), ["dev", "prod"])

    def test_existing_file_is_kept(self):
        self.path.parent.mkdir()
        self.path.write_text("mine", encoding="utf-8")
        code, _, err = self.run_script()
        self.assertEqual(code, 1)
        self.assertIn(str(self.path), err)
        self.assertEqual(self.path.read_text(encoding="utf-8"), "mine")

    def test_cancelling_creates_nothing(self):
        code, _, err = self.run_script("dev", "https://kx.example.com", "s", "prod")
        self.assertEqual(code, 1)
        self.assertIn("Cancelado", err)
        self.assertFalse(self.path.parent.exists())


if __name__ == "__main__":
    unittest.main()
