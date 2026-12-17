#!/usr/bin/env python3
"""Offline tests for cki argument and process handoff contracts."""

import io
import json
import os
import sys
import tempfile
import unittest
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import patch

import cki

EXAMPLE_PROFILES = Path(__file__).resolve().with_name("profiles.example.json")


def setUpModule():
    """Never read the real profiles file of the machine."""
    patcher = patch("ckiopts.default_profiles_path", return_value=EXAMPLE_PROFILES)
    patcher.start()
    unittest.addModuleCleanup(patcher.stop)


class TtyInput(io.StringIO):
    def isatty(self):
        return True


class CKITests(unittest.TestCase):
    def setUp(self):
        self.env_patch = patch.dict(os.environ, {}, clear=True)
        self.env_patch.start()
        self.addCleanup(self.env_patch.stop)
        self.calls = []

    def stub_processes(
        self, endpoint_code=0, auth_code=0, auth_stdout=None, auth_stderr=b"",
        login_required_once=False,
    ):
        token_json = json.dumps({
            "host": "https://kx.dev.example",
            "access_token": "access.secret",
            "expires_at": 1234567890,
        }).encode()
        token_calls = 0

        def run(command, **kwargs):
            nonlocal token_calls
            self.calls.append((command, kwargs))
            if command[:2] == [sys.executable, str(cki.AUTH_CLI)]:
                if command[2:] == ["login"]:
                    return SimpleNamespace(returncode=0, stdout=b"", stderr=b"")
                token_calls += 1
                if login_required_once and token_calls == 1:
                    return SimpleNamespace(
                        returncode=1, stdout=b"", stderr=b"LOGIN_REQUIRED: login\n"
                    )
                return SimpleNamespace(
                    returncode=auth_code,
                    stdout=auth_stdout if auth_stdout is not None else token_json,
                    stderr=auth_stderr,
                )
            return SimpleNamespace(returncode=endpoint_code, stdout=b"", stderr=b"")

        return patch("cki.subprocess.run", side_effect=run)

    def cli(self, argv):
        stdout, stderr = io.StringIO(), io.StringIO()
        with patch("sys.stdout", stdout), patch("sys.stderr", stderr):
            code = cki.main(argv)
        return code, stdout.getvalue(), stderr.getvalue()

    def test_component_clis_are_bundled_with_cki(self):
        root = Path(cki.__file__).resolve().parent
        self.assertEqual(cki.AUTH_CLI, root / "ckia.py")
        self.assertEqual(cki.ENDPOINT_CLI, root / "ckite.py")
        self.assertTrue(cki.AUTH_CLI.is_file())
        self.assertTrue(cki.ENDPOINT_CLI.is_file())

    def test_missing_profiles_file_fails_before_authentication(self):
        os.environ["CKI_PROFILES"] = "/nonexistent/profiles.json"
        stderr = io.StringIO()
        with self.stub_processes(), patch("sys.stderr", stderr), self.assertRaises(SystemExit) as raised:
            cki.main(["1+1"])
        self.assertEqual(raised.exception.code, 2)
        self.assertIn("/nonexistent/profiles.json", stderr.getvalue())
        self.assertEqual(self.calls, [])

    def test_defaults_to_dev_scratchpad_and_cli_query_wins(self):
        os.environ["KX_QUERY"] = "ignored query"
        with self.stub_processes():
            code, stdout, stderr = self.cli(["1+1"])
        self.assertEqual((code, stdout, stderr), (0, "", ""))
        auth_cmd, auth_kwargs = self.calls[0]
        endpoint_cmd, endpoint_kwargs = self.calls[1]
        self.assertEqual(auth_cmd, [sys.executable, str(cki.AUTH_CLI), "token"])
        self.assertEqual(auth_kwargs["env"]["KX_PROFILE"], "dev")
        self.assertEqual(endpoint_cmd, [sys.executable, str(cki.ENDPOINT_CLI)])
        self.assertEqual(endpoint_kwargs["input"], "1+1")
        self.assertEqual(endpoint_kwargs["env"]["KX_MODE"], "scratchpad")
        self.assertEqual(endpoint_kwargs["env"]["KX_HOST"], "https://kx.dev.example")
        self.assertEqual(endpoint_kwargs["env"]["KX_TOKEN"], "access.secret")
        self.assertNotIn("KX_QUERY", endpoint_kwargs["env"])

    def test_cli_options_override_environment_and_qsql_requires_both_targets(self):
        os.environ.update({
            "KX_PROFILE": "prod",
            "KX_MODE": "scratchpad",
            "KX_ASSEMBLY": "old-assembly",
            "KX_INSTANCE": "old-instance",
        })
        with self.stub_processes():
            code, _, _ = self.cli([
                "--mode", "qsql", "--profile", "dev", "--instance", "idb",
                "--assembly", "demo-asm", "1+1",
            ])
        self.assertEqual(code, 0)
        self.assertEqual(self.calls[0][1]["env"]["KX_PROFILE"], "dev")
        env = self.calls[1][1]["env"]
        self.assertEqual((env["KX_MODE"], env["KX_ASSEMBLY"], env["KX_INSTANCE"]),
                         ("qsql", "demo-asm", "idb"))

        self.calls.clear()
        with patch.dict(os.environ, {}, clear=True), self.stub_processes() as mocked, patch(
            "sys.stderr", io.StringIO()
        ):
            with self.assertRaises(SystemExit) as raised:
                cki.main(["--mode", "qsql", "1+1"])
        self.assertEqual(raised.exception.code, 2)
        mocked.assert_not_called()

    def test_environment_values_and_query_file(self):
        with tempfile.TemporaryDirectory() as directory:
            query_file = Path(directory) / "query.q"
            query_file.write_text("select from trade\n", encoding="utf-8")
            os.environ.update({
                "KX_PROFILE": "prod",
                "KX_MODE": "qsql",
                "KX_ASSEMBLY": "demo-asm",
                "KX_INSTANCE": "hdb",
                "KX_QUERY": str(query_file),
            })
            with self.stub_processes():
                code, _, _ = self.cli([])
        self.assertEqual(code, 0)
        self.assertEqual(self.calls[0][1]["env"]["KX_PROFILE"], "prod")
        env = self.calls[1][1]["env"]
        self.assertEqual((env["KX_MODE"], env["KX_ASSEMBLY"], env["KX_INSTANCE"]),
                         ("qsql", "demo-asm", "hdb"))
        self.assertEqual(self.calls[1][1]["input"], "select from trade\n")

    def test_positional_file_and_stdin_queries(self):
        with tempfile.TemporaryDirectory() as directory:
            query_file = Path(directory) / "query.q"
            query_file.write_text("1+2", encoding="utf-8")
            with self.stub_processes():
                code, _, _ = self.cli([str(query_file)])
            self.assertEqual(code, 0)
            self.assertEqual(self.calls[-1][1]["input"], "1+2")

        self.calls.clear()
        with self.stub_processes(), patch("sys.stdin", io.StringIO("2+3\n")):
            code, _, _ = self.cli([])
        self.assertEqual(code, 0)
        self.assertEqual(self.calls[-1][1]["input"], "2+3\n")

    def test_file_mode_forwards_file_to_qsql_endpoint(self):
        query_path = "/tmp/safe-query.q"
        os.environ.update({
            "KX_MODE": "qsql",
            "KX_ASSEMBLY": "demo-asm",
            "KX_INSTANCE": "hdb",
            "KX_QUERY": "ignored",
        })
        with self.stub_processes():
            code, stdout, stderr = self.cli(["--file", query_path])
        self.assertEqual((code, stdout, stderr), (0, "", ""))
        command, kwargs = self.calls[1]
        self.assertEqual(command, [sys.executable, str(cki.ENDPOINT_CLI), "--file", query_path])
        self.assertNotIn("input", kwargs)
        self.assertNotIn("Q_FILE", kwargs["env"])
        self.assertNotIn("KX_QUERY", kwargs["env"])
        self.assertEqual(kwargs["env"]["KX_MODE"], "qsql")
        self.assertEqual(kwargs["env"]["KX_INSTANCE"], "hdb")

    def test_q_file_uses_positional_or_kx_query_path(self):
        os.environ.update({"KX_MODE": "qsql", "KX_ASSEMBLY": "demo-asm", "KX_INSTANCE": "hdb", "Q_FILE": "1"})
        with self.stub_processes():
            code, _, _ = self.cli(["query.q"])
        self.assertEqual(code, 0)
        self.assertEqual(self.calls[1][0][-2:], ["--file", "query.q"])

        self.calls.clear()
        os.environ["KX_QUERY"] = "from-env.q"
        with self.stub_processes():
            code, _, _ = self.cli([])
        self.assertEqual(code, 0)
        self.assertEqual(self.calls[1][0][-2:], ["--file", "from-env.q"])
        self.assertNotIn("input", self.calls[1][1])

    def test_file_mode_rejects_scratchpad_raw_and_incompatible_format_before_auth(self):
        cases = (
            ({"Q_FILE": "1"}, ["query.q"]),
            ({"KX_MODE": "scratchpad"}, ["--file", "query.q"]),
            ({"KX_MODE": "qsql", "KX_RAW": "1"}, ["--file", "query.q"]),
            ({"KX_MODE": "qsql", "KX_OUT_FORMAT": "json"}, ["--file", "query.q"]),
            ({"KX_MODE": "qsql"}, ["--file", "query.q", "1+1"]),
            ({"KX_MODE": "qsql", "Q_FILE": "yes"}, ["query.q"]),
            ({"KX_MODE": "qsql", "Q_FILE": "1"}, []),
        )
        for env, args in cases:
            with self.subTest(env=env, args=args), patch.dict(
                os.environ, {"KX_ASSEMBLY": "a", "KX_INSTANCE": "i", **env}, clear=True
            ), self.stub_processes() as mocked, patch(
                "sys.stderr", io.StringIO()
            ):
                with self.assertRaises(SystemExit) as raised:
                    cki.main(args)
            self.assertEqual(raised.exception.code, 2)
            mocked.assert_not_called()
            self.assertEqual(self.calls, [])

    def test_available_daps_selects_qsql_without_assembly_or_instance(self):
        with self.stub_processes():
            code, stdout, stderr = self.cli(["available", "daps", "--profile", "default"])
        self.assertEqual((code, stdout, stderr), (0, "", ""))
        self.assertEqual(self.calls[0][1]["env"]["KX_PROFILE"], "dev")
        command, kwargs = self.calls[1]
        self.assertEqual(command, [sys.executable, str(cki.ENDPOINT_CLI), "available", "daps"])
        self.assertEqual(kwargs["env"]["KX_MODE"], "qsql")
        self.assertNotIn("KX_ASSEMBLY", kwargs["env"])
        self.assertNotIn("KX_INSTANCE", kwargs["env"])
        self.assertNotIn("input", kwargs)

    def test_available_daps_rejects_scratchpad_mode(self):
        os.environ["KX_MODE"] = "scratchpad"
        with self.stub_processes() as mocked, patch("sys.stderr", io.StringIO()):
            with self.assertRaises(SystemExit) as raised:
                cki.main(["available", "daps"])
        self.assertEqual(raised.exception.code, 2)
        mocked.assert_not_called()

    def test_login_required_runs_interactive_login_and_retries_token(self):
        terminal = TtyInput("")
        with self.stub_processes(login_required_once=True), patch(
            "builtins.open", return_value=terminal
        ), patch("sys.stdin", io.StringIO("1+1\n")):
            code, stdout, stderr = self.cli([])
        self.assertEqual((code, stdout, stderr), (0, "", ""))
        self.assertEqual(
            [call[0] for call in self.calls],
            [
                [sys.executable, str(cki.AUTH_CLI), "token"],
                [sys.executable, str(cki.AUTH_CLI), "login"],
                [sys.executable, str(cki.AUTH_CLI), "token"],
                [sys.executable, str(cki.ENDPOINT_CLI)],
            ],
        )
        self.assertTrue(self.calls[1][1]["stdin"].isatty())
        self.assertEqual(self.calls[1][1]["env"]["KX_PROFILE"], "dev")
        self.assertEqual(self.calls[-1][1]["input"], "1+1\n")

    def test_login_required_without_terminal_is_reported_unchanged(self):
        error = b"LOGIN_REQUIRED: ejecuta ckia login\n"
        with self.stub_processes(auth_code=1, auth_stderr=error), patch(
            "builtins.open", side_effect=OSError("no controlling terminal")
        ):
            code, stdout, stderr = self.cli(["1+1"])
        self.assertEqual((code, stdout, stderr), (1, "", error.decode()))
        self.assertEqual(
            [call[0] for call in self.calls], [[sys.executable, str(cki.AUTH_CLI), "token"]]
        )

    def test_other_authentication_errors_do_not_start_login(self):
        error = b"ckia: no se pudo contactar\n"
        with self.stub_processes(auth_code=1, auth_stdout=b"must-not-print", auth_stderr=error):
            code, stdout, stderr = self.cli(["1+1"])
        self.assertEqual(code, 1)
        self.assertEqual(stdout, "")
        self.assertEqual(stderr, error.decode())
        self.assertNotIn("must-not-print", stderr)
        self.assertEqual(len(self.calls), 1)

    def test_endpoint_exit_code_is_propagated(self):
        with self.stub_processes(endpoint_code=1):
            code, _, _ = self.cli(["1+1"])
        self.assertEqual(code, 1)

    def test_missing_query_on_tty_is_usage_error(self):
        with patch("sys.stdin", TtyInput("")), self.stub_processes() as mocked:
            with self.assertRaises(SystemExit) as raised, patch("sys.stderr", io.StringIO()):
                cki.main([])
        self.assertEqual(raised.exception.code, 2)
        mocked.assert_not_called()


if __name__ == "__main__":
    unittest.main()
