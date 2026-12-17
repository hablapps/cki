#!/usr/bin/env python3
"""Offline checks for the ckia CLI and token-store contract."""

import io
import json
import os
import stat
import tempfile
import unittest
from pathlib import Path
from urllib.error import HTTPError, URLError
from urllib.parse import parse_qs, urlsplit
from unittest.mock import patch

import ckia
import ckiopts

EXAMPLE_PROFILES = Path(__file__).resolve().with_name("profiles.example.json")
DEV_HOST = "https://kx.dev.example.com"
DEV_ISSUER = DEV_HOST + "/realms/insights"


def setUpModule():
    """Never read the real profiles file of the machine."""
    patcher = patch("ckiopts.default_profiles_path", return_value=EXAMPLE_PROFILES)
    patcher.start()
    unittest.addModuleCleanup(patcher.stop)


class Response:
    def __init__(self, value):
        self.body = json.dumps(value).encode()

    def __enter__(self):
        return self

    def __exit__(self, *_):
        return False

    def read(self):
        return self.body


class Stdin:
    def __init__(self, terminal):
        self.terminal = terminal

    def isatty(self):
        return self.terminal


def write_store(path, store):
    path.parent.mkdir(parents=True, exist_ok=True, mode=0o700)
    path.write_text(json.dumps(store), encoding="utf-8")


class CKIATests(unittest.TestCase):
    def setUp(self):
        self.temp = tempfile.TemporaryDirectory()
        self.addCleanup(self.temp.cleanup)
        self.path = Path(self.temp.name) / "private" / "credentials.json"
        self.env = patch.dict(
            os.environ,
            {"CKIA_CREDENTIALS": str(self.path), "KX_PROFILE": "dev"},
            clear=True,
        )
        self.env.start()
        self.addCleanup(self.env.stop)

    def run_cli(self, argv):
        stdout, stderr = io.StringIO(), io.StringIO()
        with patch("sys.stdout", stdout), patch("sys.stderr", stderr):
            code = ckia.main(argv)
        return code, stdout.getvalue(), stderr.getvalue()

    def test_profiles_and_oob_url(self):
        _, profiles = ckiopts.load_profiles({})
        with patch.dict(os.environ, {"KX_PROFILE": "default"}, clear=True):
            self.assertEqual(ckia.selected_profile().name, "dev")
        with patch.dict(os.environ, {"KX_PROFILE": "PROD"}, clear=True):
            self.assertEqual(ckia.selected_profile().name, "prod")
        query = parse_qs(urlsplit(ckia.authorization_url(profiles["dev"])).query)
        self.assertEqual(query["client_id"], ["insights-app"])
        self.assertEqual(query["redirect_uri"], [ckia.REDIRECT_URI])
        self.assertEqual(query["scope"], ["openid profile email"])
        self.assertEqual(
            urlsplit(ckia.authorization_url(profiles["prod"])).path,
            "/realms/insights/protocol/openid-connect/auth",
        )
        self.assertEqual(
            ckia.endpoint(profiles["prod"], "token"),
            "https://kx.example.com/realms/insights/protocol/openid-connect/token",
        )
        with patch.dict(os.environ, {"XDG_CONFIG_HOME": "/tmp/ckia-test"}, clear=True):
            self.assertEqual(ckia.credentials_path(), Path("/tmp/ckia-test/cki-authentication/credentials.json"))

    def test_login_saves_private_tokens_and_never_prints_them(self):
        write_store(self.path, {"prod": {"kept": True}, "dev": {"old": True}})
        calls = []

        def open_request(request, timeout):
            calls.append((request, timeout))
            return Response(
                {
                    "access_token": "access-secret",
                    "refresh_token": "refresh-secret",
                    "id_token": "id-secret",
                    "expires_in": 60,
                    "refresh_expires_in": 600,
                }
            )

        with patch("sys.stdin", Stdin(True)), patch("ckia.getpass.getpass", return_value="one-time-code"), patch(
            "ckia.urlopen", side_effect=open_request
        ), patch("ckia.time.time", return_value=1000):
            code, stdout, stderr = self.run_cli(["login"])

        self.assertEqual(code, 0)
        self.assertEqual(stdout, "")
        self.assertNotIn("access-secret", stderr)
        self.assertNotIn("refresh-secret", stderr)
        self.assertNotIn("id-secret", stderr)
        self.assertNotIn("one-time-code", stderr)
        self.assertEqual(calls[0][1], ckia.TOKEN_TIMEOUT)
        self.assertEqual(parse_qs(calls[0][0].data.decode())["code"], ["one-time-code"])
        store = json.loads(self.path.read_text(encoding="utf-8"))
        self.assertEqual(store["dev"], {
            "issuer": DEV_ISSUER,
            "access_token": "access-secret",
            "refresh_token": "refresh-secret",
            "id_token": "id-secret",
            "expires_at": 1060,
            "refresh_expires_at": 1600,
        })
        self.assertEqual(store["prod"], {"kept": True})
        self.assertEqual(stat.S_IMODE(self.path.stat().st_mode), 0o600)
        self.assertEqual(stat.S_IMODE(self.path.parent.stat().st_mode), 0o700)

    def test_login_requires_a_tty(self):
        with patch("sys.stdin", Stdin(False)), patch("ckia.urlopen") as open_request:
            code, stdout, stderr = self.run_cli(["login"])
        self.assertEqual(code, 1)
        self.assertEqual(stdout, "")
        self.assertIn("terminal interactiva", stderr)
        open_request.assert_not_called()

    def test_atomic_store_failure_keeps_previous_credentials(self):
        previous = {"dev": {"access_token": "old"}}
        write_store(self.path, previous)
        with patch("ckia.os.replace", side_effect=OSError("rename failed")):
            with self.assertRaises(ckia.CKIAError):
                ckia.save_store(self.path, {"dev": {"access_token": "new"}})
        self.assertEqual(json.loads(self.path.read_text(encoding="utf-8")), previous)
        self.assertEqual(list(self.path.parent.glob(f".{self.path.name}.*")), [])

    def test_valid_token_is_emitted_as_json_without_network(self):
        write_store(self.path, {"dev": {
            "issuer": DEV_ISSUER,
            "access_token": "access-secret",
            "refresh_token": "refresh-secret",
            "id_token": "id-secret",
            "expires_at": 100.5,
        }})
        with patch("ckia.time.time", return_value=100), patch("ckia.urlopen") as open_request:
            code, stdout, stderr = self.run_cli(["token"])
        self.assertEqual(code, 0)
        self.assertEqual(json.loads(stdout), {
            "host": DEV_HOST,
            "access_token": "access-secret",
            "expires_at": 100.5,
        })
        self.assertEqual(stderr, "")
        open_request.assert_not_called()
        self.assertEqual(stat.S_IMODE(self.path.stat().st_mode), 0o600)

    def test_exact_expiration_refreshes_and_persists_rotation(self):
        write_store(self.path, {
            "dev": {
                "issuer": DEV_ISSUER,
                "access_token": "old-access",
                "refresh_token": "old-refresh",
                "id_token": "kept-id",
                "expires_at": 100,
                "refresh_expires_at": 200,
            },
            "prod": {"access_token": "other-profile"},
        })
        calls = []

        def open_request(request, timeout):
            calls.append(request)
            return Response({
                "access_token": "new-access",
                "refresh_token": "new-refresh",
                "expires_in": 10,
                "refresh_expires_in": 300,
            })

        with patch("ckia.urlopen", side_effect=open_request), patch("ckia.time.time", return_value=100):
            code, stdout, stderr = self.run_cli(["token"])

        self.assertEqual(code, 0)
        self.assertEqual(stderr, "")
        self.assertEqual(json.loads(stdout)["access_token"], "new-access")
        self.assertEqual(parse_qs(calls[0].data.decode()), {
            "grant_type": ["refresh_token"],
            "client_id": ["insights-app"],
            "refresh_token": ["old-refresh"],
        })
        store = json.loads(self.path.read_text(encoding="utf-8"))
        self.assertEqual(store["dev"]["refresh_token"], "new-refresh")
        self.assertEqual(store["dev"]["id_token"], "kept-id")
        self.assertEqual(store["dev"]["expires_at"], 110)
        self.assertEqual(store["dev"]["refresh_expires_at"], 400)
        self.assertEqual(store["prod"], {"access_token": "other-profile"})

    def test_refresh_without_rotation_preserves_refresh_and_id_tokens(self):
        write_store(self.path, {"dev": {
            "issuer": DEV_ISSUER,
            "access_token": "old-access",
            "refresh_token": "old-refresh",
            "id_token": "old-id",
            "expires_at": 100,
            "refresh_expires_at": 500,
        }})
        with patch("ckia.urlopen", return_value=Response({
            "access_token": "new-access",
            "expires_in": 60,
        })), patch("ckia.time.time", return_value=100):
            code, stdout, stderr = self.run_cli(["token"])
        self.assertEqual(code, 0)
        self.assertEqual(stderr, "")
        self.assertEqual(json.loads(stdout)["access_token"], "new-access")
        store = json.loads(self.path.read_text(encoding="utf-8"))
        self.assertEqual(store["dev"]["refresh_token"], "old-refresh")
        self.assertEqual(store["dev"]["id_token"], "old-id")
        self.assertEqual(store["dev"]["refresh_expires_at"], 500)

    def test_no_credentials_and_expired_refresh_require_login_without_tty(self):
        with patch("sys.stdin", Stdin(False)), patch("ckia.urlopen") as open_request:
            code, stdout, stderr = self.run_cli(["token"])
        self.assertEqual(code, 1)
        self.assertEqual(stdout, "")
        self.assertIn("LOGIN_REQUIRED", stderr)
        open_request.assert_not_called()

        write_store(self.path, {"dev": {
            "issuer": DEV_ISSUER,
            "access_token": "expired-access",
            "refresh_token": "expired-refresh",
            "id_token": "id",
            "expires_at": 100,
            "refresh_expires_at": 100,
        }})
        with patch("sys.stdin", Stdin(False)), patch("ckia.time.time", return_value=100), patch(
            "ckia.urlopen"
        ) as open_request:
            code, stdout, stderr = self.run_cli(["token"])
        self.assertEqual(code, 1)
        self.assertEqual(stdout, "")
        self.assertIn("LOGIN_REQUIRED", stderr)
        open_request.assert_not_called()

    def test_invalid_refresh_error_does_not_leak_tokens_or_provider_body(self):
        write_store(self.path, {"dev": {
            "issuer": DEV_ISSUER,
            "access_token": "expired-access",
            "refresh_token": "refresh-secret",
            "id_token": "id-secret",
            "expires_at": 100,
        }})
        error = HTTPError(
            "https://kx.dev.example.com/token",
            400,
            "Bad Request",
            None,
            io.BytesIO(b'{"error":"invalid_grant","error_description":"do not leak"}'),
        )
        with patch("ckia.time.time", return_value=100), patch("ckia.urlopen", side_effect=error):
            code, stdout, stderr = self.run_cli(["token"])
        self.assertEqual(code, 1)
        self.assertEqual(stdout, "")
        self.assertIn("LOGIN_REQUIRED", stderr)
        self.assertNotIn("refresh-secret", stderr)
        self.assertNotIn("id-secret", stderr)
        self.assertNotIn("do not leak", stderr)

    def test_operational_refresh_failures_do_not_request_login(self):
        failures = (
            URLError("network unavailable"),
            HTTPError(
                "https://kx.dev.example.com/token",
                503,
                "Unavailable",
                None,
                io.BytesIO(b'{"error":"temporarily_unavailable","error_description":"do not leak"}'),
            ),
        )
        for failure in failures:
            with self.subTest(failure=type(failure).__name__):
                write_store(self.path, {"dev": {
                    "issuer": DEV_ISSUER,
                    "access_token": "expired-access",
                    "refresh_token": "refresh-secret",
                    "id_token": "id-secret",
                    "expires_at": 100,
                }})
                with patch("ckia.time.time", return_value=100), patch("ckia.urlopen", side_effect=failure):
                    code, stdout, stderr = self.run_cli(["token"])
                self.assertEqual(code, 1)
                self.assertEqual(stdout, "")
                self.assertNotIn("LOGIN_REQUIRED", stderr)
                self.assertNotIn("refresh-secret", stderr)
                self.assertNotIn("do not leak", stderr)

    def test_tokens_are_never_sent_to_another_server(self):
        record = {
            "access_token": "access-secret",
            "refresh_token": "refresh-secret",
            "id_token": "id-secret",
            "expires_at": 200,
        }
        others = ({}, {"issuer": "https://old.example.com/realms/insights"}, {"issuer": DEV_HOST + "/realms/old"})
        for other in others:
            for now in (100, 300):  # valid and expired access token
                with self.subTest(other=other, now=now):
                    write_store(self.path, {"dev": {**record, **other}})
                    with patch("ckia.time.time", return_value=now), patch("ckia.urlopen") as open_request:
                        code, stdout, stderr = self.run_cli(["token"])
                    self.assertEqual((code, stdout), (1, ""))
                    self.assertTrue(stderr.startswith("LOGIN_REQUIRED"))
                    self.assertNotIn("secret", stderr)
                    open_request.assert_not_called()

    def test_client_id_comes_from_the_profile(self):
        path = Path(self.temp.name) / "profiles.json"
        path.write_text(json.dumps({"default": "dev", "profiles": {
            "dev": {"host": DEV_HOST, "realm": "insights", "client_id": "custom"}}}), encoding="utf-8")
        write_store(self.path, {"dev": {
            "issuer": DEV_ISSUER, "access_token": "a", "refresh_token": "r", "id_token": "i", "expires_at": 1,
        }})
        calls = []

        def open_request(request, timeout):
            calls.append(request)
            return Response({"access_token": "new", "expires_in": 60})

        with patch.dict(os.environ, {"CKI_PROFILES": str(path)}), patch("ckia.urlopen", side_effect=open_request):
            self.assertEqual(self.run_cli(["token"])[0], 0)
            url = ckia.authorization_url(ckia.selected_profile())
        self.assertEqual(parse_qs(calls[0].data.decode())["client_id"], ["custom"])
        self.assertEqual(parse_qs(urlsplit(url).query)["client_id"], ["custom"])

    def test_missing_profiles_file_is_reported(self):
        with patch.dict(os.environ, {"CKI_PROFILES": "/nonexistent/profiles.json"}):
            code, stdout, stderr = self.run_cli(["token"])
        self.assertEqual((code, stdout), (1, ""))
        self.assertIn("/nonexistent/profiles.json", stderr)

    def test_usage_errors_exit_with_status_two(self):
        stdout, stderr = io.StringIO(), io.StringIO()
        with patch("sys.stdout", stdout), patch("sys.stderr", stderr):
            with self.assertRaises(SystemExit) as raised:
                ckia.main([])
        self.assertEqual(raised.exception.code, 2)

    def test_token_response_rejects_invalid_expiry(self):
        response = {
            "access_token": "access",
            "refresh_token": "refresh",
            "id_token": "identity",
        }
        for expires_in in (True, -1, float("nan"), "60"):
            with self.subTest(expires_in=expires_in), self.assertRaises(ckia.CKIAError):
                ckia.token_record({**response, "expires_in": expires_in}, now=100)

    def test_token_response_rejects_non_visible_credentials(self):
        response = {
            "access_token": "access",
            "refresh_token": "refresh",
            "id_token": "identity",
            "expires_in": 60,
        }
        for field in ("access_token", "refresh_token", "id_token"):
            with self.subTest(field=field), self.assertRaises(ckia.CKIAError):
                ckia.token_record({**response, field: "bad token"}, now=100)


if __name__ == "__main__":
    unittest.main()
