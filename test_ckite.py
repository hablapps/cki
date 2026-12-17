#!/usr/bin/env python3
"""Offline contract checks; run with ``python3 test_ckite.py``."""

import base64
import io
import json
import os
import tempfile
import unittest
from pathlib import Path
from urllib.error import HTTPError, URLError
from urllib.parse import parse_qs, urlsplit
from unittest.mock import Mock, patch

import ckibt
import ckite
from ckidl import render_error
from ckite import (
    CKIError,
    CKITimeout,
    client_timeout_message,
    parse_version,
    qsql_body,
    qsql_path,
    resolve_client_timeout,
    resolve_dap,
    qsql_server_timeout_message,
    validate_host,
)


def must_fail(fn):
    try:
        fn()
    except CKIError:
        return
    raise AssertionError("expected CKIError")


def encoded(value):
    return json.dumps(value).encode("utf-8")


def qsql_classified(value, alias_type="atomic", table_schema=-7, header=None):
    return encoded({
        "header": {"rc": 0, **(header or {})},
        "payload": [value, alias_type, table_schema],
    })


def scratchpad_classified(value, alias_type="atomic"):
    if alias_type != "atomic" or not isinstance(value, int):
        raise AssertionError("fixture only covers a numeric atomic Scratchpad result")
    return encoded({"error": False, "data": f"{value}\n`atomic\n-7h\n"})


def assert_envelope(data, source, stage, success, response_body, error, output_format="pretty", csv_separator=None):
    if not success and output_format == "pretty":
        assert data.decode("utf-8") == render_error({"success": False, "error": error})
        return {"error": error}

    response = None
    if success:
        api_response = json.loads(response_body)
        response = api_response.get("payload" if source == "qsql" else "data")
    envelope = json.loads(data)
    extra = envelope.get("source_extra_info")
    expected = {
        "source": source,
        "stage": stage,
        "success": success,
        "response": response,
        "source_extra_info": extra,
        "error": error,
    }
    if output_format is not None:
        expected["output_format"] = output_format
    if csv_separator is not None:
        expected["csv_separator"] = csv_separator
    assert isinstance(extra, dict)
    if source == "qsql":
        expected_keys = {"auditID", "corr", "logCorr", "rcvTS", "http", "api"}
        if not success:
            expected_keys.update(("rc", "ac"))
        assert set(extra) == expected_keys
    else:
        expected_keys = {"sessionID", "memory"}
        if not success:
            expected_keys.add("stacktrace")
        assert set(extra) == expected_keys
        assert set(extra["memory"]) == {"limit", "used", "heap"}
    assert envelope == expected, (envelope, expected)
    return envelope


def token_with_username(username):
    payload = base64.urlsafe_b64encode(
        json.dumps({"preferred_username": username}).encode()
    ).decode().rstrip("=")
    return f"header.{payload}.signature"


class Response:
    def __init__(self, body):
        self.body = body

    def __enter__(self):
        return self

    def __exit__(self, *_):
        return False

    def read(self):
        return self.body


def fake_urlopen(bodies, calls):
    replies = iter(bodies)

    def open_request(req, timeout):
        calls.append((req, timeout))
        return Response(next(replies))

    return open_request


class CapturedStdout:
    def __init__(self):
        self.buffer = io.BytesIO()

    def write(self, value):
        return self.buffer.write(value.encode("utf-8"))


KX_ENV = {
    "KX_HOST": "https://kx.dev.example/",
    "KX_TOKEN": "test-token",
    "KX_ASSEMBLY": "demo-asm",
    "KX_INSTANCE": "hdb",
}
BACKTRACE_FIXTURES = Path(__file__).with_name("testdata") / "backtrace"


def backtrace_fixture(name):
    with (BACKTRACE_FIXTURES / name).open(encoding="utf-8") as source:
        return json.load(source)


def fixture_api_response(case):
    if "response" in case:
        return backtrace_fixture(case["response"])
    envelope = backtrace_fixture(case["envelope"])
    extra = envelope["source_extra_info"]
    if case["mode"] == "qsql":
        message = envelope["error"]["message"]
        diagnostic = message.split(": API: ", 1)[-1].removeprefix("(unexpected) ")
        return {
            "header": {
                **extra,
                "rc": extra["rc"],
                "ac": extra["ac"],
                "ai": diagnostic,
            },
            "payload": [],
        }
    message = envelope["error"]["message"]
    diagnostic = message.removeprefix("API: (unexpected) ").removeprefix("API: ")
    return {
        "error": True,
        "errorMsg": diagnostic,
        "data": None,
        "stacktrace": extra["stacktrace"],
        "sessionID": extra["sessionID"],
        "memory": extra["memory"],
    }


def check_arguments_and_timeouts():
    assert validate_host("https://kx.dev.example/") == "https://kx.dev.example"
    for host in (
        "http://kx.dev.example",
        "https://user@kx.dev.example",
        "https://kx.dev.example/path",
        "https://kx.dev.example?query=1",
    ):
        must_fail(lambda host=host: validate_host(host))

    assert parse_version("insights-1.20.1") == (1, 20, 1)
    assert resolve_client_timeout(60) == 65
    assert resolve_client_timeout(60, 20) == 20
    target = "https://kx.example.com::demo-asm-hdb"
    assert client_timeout_message(10, 60, target, "POST", "servicegateway/qe/kxi/qsql") == (
        "TIMEOUT: 10s at https://kx.example.com::demo-asm-hdb; "
        "SERVER could still be running for at most 50s"
    )
    assert client_timeout_message(60, 60, target, "POST", "servicegateway/qe/kxi/qsql") == (
        "TIMEOUT: 60s at https://kx.example.com::demo-asm-hdb"
    )
    assert client_timeout_message(10, 60, target, "GET", "api/config") == (
        "TIMEOUT: 10s at https://kx.example.com::demo-asm-hdb"
    )
    assert client_timeout_message(
        10, 60, "https://kx.example.com::scratchpad", "POST", ckite.SCRATCHPAD_ENDPOINT
    ) == (
        "TIMEOUT: 10s at https://kx.example.com::scratchpad; "
        "SERVER could still be running for at most 50s"
    )

    timeout_body = '{"header":{"ai":"Request timed out, timeout=1s, details"}}'
    assert qsql_server_timeout_message(
        "POST", "servicegateway/qe/kxi/qsql", timeout_body, target
    ) == "TIMEOUT: 1s at https://kx.example.com::demo-asm-hdb"
    assert qsql_server_timeout_message(
        "POST", "servicegateway/qe/api/v3/meta", timeout_body, target
    ) is None
    assert qsql_server_timeout_message(
        "POST", "servicegateway/qe/kxi/qsql", '{"header":{"ai":"other error"}}', target
    ) is None


def check_dap_contract():
    assert qsql_path((1, 18, 0)) == "servicegateway/qe/kxi/qsql"
    assert qsql_path((2, 0, 0)) == "servicegateway/qe/kxi/qsql"
    for unsupported in ((1, 13, 9), (1, 14, 0), (1, 17, 9)):
        must_fail(lambda unsupported=unsupported: qsql_path(unsupported))

    standard = {
        "payload": {
            "dap": [
                {"assembly": "demo-asm", "instance": "hdb", "dap": "demo-asm-dap-hdb-1:5080"},
                {"assembly": "demo-asm", "instance": "hdb", "dap": "demo-asm-dap-hdb-0:5080"},
                {"assembly": "demo-asm", "instance": "hdb", "dap": None},
                {"assembly": "demo-asm", "instance": "idb", "dap": "demo-asm-dap-idb-0:5080"},
                {
                    "assembly": "demo-asm-extra",
                    "instance": "hdb",
                    "dap": "demo-asm-extra-dap-hdb-0:5080",
                },
            ]
        }
    }
    assert resolve_dap(standard, "demo-asm", "hdb") == (
        "demo-asm",
        "demo-asm-dap-hdb-0:5080",
    )
    for malformed in ([], {}, {"payload": []}, {"payload": {"dap": {}}}):
        must_fail(lambda malformed=malformed: resolve_dap(malformed, "demo-asm", "hdb"))

    qe = {
        "payload": {
            "dap": [
                {
                    "assembly": "demo-asm-qe",
                    "instance": "hdb",
                    "dap": "demo-asm-qe-dap-hdb-0:5080",
                }
            ]
        }
    }
    assert resolve_dap(qe, "demo-asm", "hdb") == (
        "demo-asm-qe",
        "demo-asm-qe-dap-hdb-0:5080",
    )
    must_fail(lambda: resolve_dap(qe, "demo-asm-qe", "hdb"))
    must_fail(lambda: resolve_dap(standard, "demo-asm", "rdb"))

    for invalid_dap in (
        "demo-asm-other-hdb-0:5080",
        "demo-asm-dap-hdb-0",
        "demo-asm-dap-hdb-0:port",
        "demo-asm-dap-idb-0:5080",
    ):
        malformed = {
            "payload": {
                "dap": [{"assembly": "demo-asm", "instance": "hdb", "dap": invalid_dap}]
            }
        }
        must_fail(lambda malformed=malformed: resolve_dap(malformed, "demo-asm", "hdb"))

    ambiguous = {
        "payload": {
            "dap": [
                {"assembly": "demo-asm", "instance": "hdb", "dap": "demo-asm-dap-hdb-0:5080"},
                {
                    "assembly": "demo-asm-qe",
                    "instance": "hdb",
                    "dap": "demo-asm-qe-dap-hdb-0:5081",
                },
            ]
        }
    }
    must_fail(lambda: resolve_dap(ambiguous, "demo-asm", "hdb"))

    body = qsql_body("1+1", "demo-asm", "demo-asm-dap-hdb-0:5080", 1.001)
    assert body == {
        "query": "1+1",
        "scope": {
            "affinity": "soft",
            "assembly": "demo-asm",
            "dap": "demo-asm-dap-hdb-0:5080",
        },
        "opts": {"timeout": 1001},
    }


def check_run_api_contract():
    calls = []
    raw_result = b'{"header":{"rc":0},"payload":1}\n'
    bodies = [
        encoded({"version": "insights-1.20.1"}),
        encoded({"queryEnvironmentsEnabled": True}),
        encoded(
            {
                "payload": {
                    "dap": [
                        {
                            "assembly": "demo-asm-qe",
                            "instance": "hdb",
                            "dap": "demo-asm-qe-dap-hdb-0:5080",
                        }
                    ]
                }
            }
        ),
        raw_result,
    ]
    with patch.dict(os.environ, KX_ENV), patch(
        "ckite.urlopen", side_effect=fake_urlopen(bodies, calls)
    ):
        result = ckite.run("1+1", server_timeout=1.001, client_timeout=4)

    assert result == raw_result
    assert [req.get_method() for req, _ in calls] == ["GET", "GET", "POST", "POST"]
    assert [req.full_url for req, _ in calls] == [
        "https://kx.dev.example/kxicontroller/config",
        "https://kx.dev.example/api/config",
        "https://kx.dev.example/servicegateway/qe/api/v3/meta",
        "https://kx.dev.example/servicegateway/qe/kxi/qsql",
    ]
    assert [timeout for _, timeout in calls] == [4, 4, 4, 4]
    assert all(req.get_header("Authorization") == "Bearer test-token" for req, _ in calls)
    assert all(req.get_header("Accept") == "application/json" for req, _ in calls)
    assert calls[2][0].get_header("Content-type") == "application/json"
    assert calls[3][0].get_header("Content-type") == "application/json"
    assert json.loads(calls[2][0].data) == {"advanced": True}
    assert json.loads(calls[3][0].data) == {
        "query": "1+1",
        "scope": {
            "affinity": "soft",
            "assembly": "demo-asm-qe",
            "dap": "demo-asm-qe-dap-hdb-0:5080",
        },
        "opts": {"timeout": 1001},
    }


def check_available_daps_contract():
    metadata = {
        "payload": {
            "dap": [
                {"assembly": "demo-asm", "instance": "hdb", "dap": "demo-asm-dap-hdb-0:5080", "extra": 1},
                {"assembly": "demo-asm", "instance": "hdb", "dap": None},
                {"assembly": "demo-asm", "instance": "hdb", "dap": ""},
                {"assembly": "demo-asm", "instance": None, "dap": "demo-asm-dap-hdb-1:5080"},
                None,
            ]
        }
    }
    expected_daps = [
        {"assembly": "demo-asm", "instance": "hdb", "dap": "demo-asm-dap-hdb-0:5080"}
    ]
    assert ckite.available_daps(metadata) == expected_daps

    calls = []
    bodies = [
        encoded({"version": "insights-1.20.1"}),
        encoded({"queryEnvironmentsEnabled": True}),
        encoded(metadata),
    ]
    stdout = io.StringIO()
    env = {
        "KX_HOST": KX_ENV["KX_HOST"],
        "KX_TOKEN": KX_ENV["KX_TOKEN"],
        "KX_MODE": "qsql",
        "KX_RAW": "1",
        "KX_OUT_FORMAT": "not-a-format",
    }
    with patch.dict(os.environ, env, clear=True), patch(
        "ckite.urlopen", side_effect=fake_urlopen(bodies, calls)
    ), patch("ckite.sys.stdout", stdout):
        assert ckite.main(["available", "daps"]) == 0

    assert stdout.getvalue() == json.dumps(expected_daps, separators=(",", ":")) + "\n"
    assert [req.get_method() for req, _ in calls] == ["GET", "GET", "POST"]
    assert [req.full_url for req, _ in calls] == [
        "https://kx.dev.example/kxicontroller/config",
        "https://kx.dev.example/api/config",
        "https://kx.dev.example/servicegateway/qe/api/v3/meta",
    ]
    assert [timeout for _, timeout in calls] == [60, 60, 60]
    assert json.loads(calls[2][0].data) == {"advanced": True}

    invalid_metadata = encoded({"payload": {}})
    stdout = io.StringIO()
    stderr = io.StringIO()
    bodies = [
        encoded({"version": "insights-1.20.1"}),
        encoded({"queryEnvironmentsEnabled": True}),
        invalid_metadata,
    ]
    with patch.dict(os.environ, env, clear=True), patch(
        "ckite.urlopen", side_effect=fake_urlopen(bodies, [])
    ), patch("ckite.sys.stdout", stdout), patch("ckite.sys.stderr", stderr):
        assert ckite.main(["available", "daps"]) == 1
    assert stdout.getvalue() == ""
    assert_envelope(
        stderr.getvalue().encode("ascii"),
        "qsql",
        "discovery",
        False,
        invalid_metadata,
        {"kind": "api", "message": "API: (unexpected) respuesta de metadata inválida: falta payload.dap[]"},
        output_format=None,
    )

    for mode_env in ({"KX_MODE": "scratchpad"}, {}):
        with patch.dict(os.environ, mode_env, clear=True), patch(
            "ckite.sys.stderr", io.StringIO()
        ):
            try:
                ckite.main(["available", "daps"])
            except SystemExit as exc:
                assert exc.code == 2
            else:
                raise AssertionError("expected available daps to require qsql mode")


def check_scratchpad_api_contract():
    token = token_with_username("test-user")
    calls = []
    raw_result = b'{"error":false,"data":"1"}'
    bodies = [encoded({"version": "insights-1.20.1"}), raw_result]
    env = {"KX_HOST": "https://kx.dev.example", "KX_TOKEN": token}

    assert ckite.scratchpad_username(token) == "test-user"
    assert ckite.scratchpad_body("1+1", "text")["returnFormat"] == "text"
    for invalid_token in (
        "opaque-token",
        token_with_username(" "),
        token_with_username("test-user\r\nX-Injected: value"),
    ):
        must_fail(lambda invalid_token=invalid_token: ckite.scratchpad_username(invalid_token))

    with patch.dict(os.environ, env, clear=True), patch(
        "ckite.uuid.uuid4", return_value="request-id"
    ), patch("ckite.urlopen", side_effect=fake_urlopen(bodies, calls)):
        result = ckite.run_scratchpad("1+1", server_timeout=1.0, client_timeout=4)

    assert result == raw_result
    assert [req.get_method() for req, _ in calls] == ["GET", "POST"]
    assert [req.full_url for req, _ in calls] == [
        "https://kx.dev.example/kxicontroller/config",
        "https://kx.dev.example/scratchpadmanager/scratchpad/display",
    ]
    assert [timeout for _, timeout in calls] == [4, 4]
    headers = {name.lower(): value for name, value in calls[1][0].header_items()}
    assert headers["authorization"] == f"Bearer {token}"
    assert headers["username"] == "test-user"
    assert headers["json"] == "true"
    assert headers["accept"] == "application/json"
    assert headers["content-type"] == "application/json"
    assert headers["timeout"] == "1"
    assert json.loads(calls[1][0].data) == {
        "expression": "1+1",
        "language": "q",
        "context": ".",
        "sampleFn": "first",
        "sampleSize": 10000,
        "requestID": "request-id",
        "returnFormat": "text",
    }

    calls = []
    old_host = [encoded({"version": "insights-1.17.9"})]
    with patch.dict(os.environ, env, clear=True), patch(
        "ckite.urlopen", side_effect=fake_urlopen(old_host, calls)
    ):
        must_fail(lambda: ckite.run_scratchpad("1+1"))
    assert len(calls) == 1
    assert calls[0][1] == ckite.DEFAULT_SERVER_TIMEOUT + 5


def check_request_timeout_handling():
    target = "https://kx.dev.example::demo-asm-hdb"
    args = ("https://kx.dev.example", "token", "POST", "servicegateway/qe/kxi/qsql", 10, 60, target)

    def timeout_from(error, response_body=None):
        try:
            ckite.request(*args)
        except CKITimeout as exc:
            assert str(exc) == error
            assert exc.kind == "timeout"
            assert exc.response_body == response_body
            return
        raise AssertionError("expected CKITimeout")

    with patch("ckite.urlopen", side_effect=TimeoutError()):
        timeout_from(
            "TIMEOUT: 10s at https://kx.dev.example::demo-asm-hdb; "
            "SERVER could still be running for at most 50s"
        )

    with patch("ckite.urlopen", side_effect=URLError(TimeoutError())):
        timeout_from(
            "TIMEOUT: 10s at https://kx.dev.example::demo-asm-hdb; "
            "SERVER could still be running for at most 50s"
        )

    timeout_body = b'{"header":{"ai":"Request timed out, timeout=1s"},"payload":[]}'
    timeout_error = HTTPError(
        "https://kx.dev.example/servicegateway/qe/kxi/qsql",
        400,
        "Bad Request",
        None,
        io.BytesIO(timeout_body),
    )
    with patch("ckite.urlopen", side_effect=timeout_error):
        timeout_from("TIMEOUT: 1s at https://kx.dev.example::demo-asm-hdb", timeout_body)

    http_body = b'{"header":{"rc":10,"ai":"query failed"},"payload":[]}'
    http_error = HTTPError(
        "https://kx.dev.example/servicegateway/qe/kxi/qsql",
        400,
        "Bad Request",
        None,
        io.BytesIO(http_body),
    )
    with patch("ckite.urlopen", side_effect=http_error):
        try:
            ckite.request(*args)
        except CKIError as exc:
            assert str(exc) == "HTTP 400: POST servicegateway/qe/kxi/qsql"
            assert exc.kind == "http"
            assert exc.response_body == http_body
        else:
            raise AssertionError("expected CKIError")

    with patch("ckite.urlopen", side_effect=URLError("connection reset")):
        try:
            ckite.request(*args)
        except CKIError as exc:
            assert str(exc) == "POST servicegateway/qe/kxi/qsql: connection reset"
            assert exc.kind == "transport"
        else:
            raise AssertionError("expected CKIError")


def check_route_guards_fail_closed():
    with patch.dict(os.environ, KX_ENV):
        calls = []
        old_version = [encoded({"version": "insights-1.17.9"})]
        with patch("ckite.urlopen", side_effect=fake_urlopen(old_version, calls)):
            must_fail(lambda: ckite.run("1+1"))
        assert len(calls) == 1

        calls = []
        invalid_configs = (
            {"queryEnvironmentsEnabled": False},
            {},
            {"queryEnvironmentsEnabled": "true"},
        )
        for api_config in invalid_configs:
            calls = []
            disabled_qe = [
                encoded({"version": "insights-1.20.1"}),
                encoded(api_config),
            ]
            with patch("ckite.urlopen", side_effect=fake_urlopen(disabled_qe, calls)):
                must_fail(lambda: ckite.run("1+1"))
            assert len(calls) == 2


def check_cli_raw_output_contract():
    class BinaryStdout:
        def __init__(self):
            self.buffer = io.BytesIO()

        def write(self, value):
            return self.buffer.write(value.encode("utf-8"))

    cases = (
        ("qsql", b' {"header":{"rc":0},"payload":1} \r\n', 0),
        ("qsql", b'{"header":{"rc":10,"ai":"query failed"},"payload":[]}\n', 1),
        ("scratchpad", b' {"error":false,"data":"1"} \r\n', 0),
        ("scratchpad", b'{"error":true,"errorMsg":"q failed","data":null}\n', 1),
    )
    for mode, response, expected_code in cases:
        stdout = BinaryStdout()
        stderr = io.StringIO()
        query = " 1+1\n"
        with patch.dict(
            os.environ,
            {"KX_MODE": mode, "KX_RAW": "1", "KX_OUT_FORMAT": "invalid"},
            clear=True,
        ), patch("ckite.run", return_value=response) as run_qsql, patch(
            "ckite.run_scratchpad", return_value=response
        ) as run_scratchpad, patch("ckite.wrap_classification_query_mapped", return_value=("wrapped", None)) as wrap, patch(
            "ckite.sys.stdout", stdout
        ), patch("ckite.sys.stderr", stderr):
            assert ckite.main([query]) == expected_code
        wrap.assert_not_called()
        if mode == "scratchpad":
            run_scratchpad.assert_called_once_with(query, 55.0, None, return_format="text")
        else:
            run_qsql.assert_called_once_with(query, 55.0, None)
        assert stdout.buffer.getvalue() == response
        assert stderr.getvalue() == ""

    response = b' {"header":{"rc":10,"ai":"query failed"}}\r\n'
    error = CKIError("HTTP 400: POST servicegateway/qe/kxi/qsql", response, stage="execution", kind="http")
    stdout = BinaryStdout()
    stderr = io.StringIO()
    with patch.dict(os.environ, {"KX_MODE": "qsql", "KX_RAW": "1", "KX_OUT_FORMAT": "invalid"}, clear=True), patch(
        "ckite.run", side_effect=error
    ), patch("ckite.sys.stdout", stdout), patch("ckite.sys.stderr", stderr):
        assert ckite.main(["1+1"]) == 1
    assert stdout.buffer.getvalue() == response
    assert stderr.getvalue() == ""

    error = CKIError("execution failed", stage="execution", kind="http")
    stdout = BinaryStdout()
    stderr = io.StringIO()
    with patch.dict(os.environ, {"KX_MODE": "qsql", "KX_RAW": "1"}, clear=True), patch(
        "ckite.run", side_effect=error
    ), patch("ckite.sys.stdout", stdout), patch("ckite.sys.stderr", stderr):
        assert ckite.main(["1+1"]) == 1
    assert stdout.buffer.getvalue() == b""
    assert_envelope(
        stderr.getvalue().encode("ascii"),
        "qsql",
        "execution",
        False,
        None,
        {"kind": "http", "message": "execution failed"},
        output_format=None,
    )

    for args in (("--output", "out.csv", "1+1"), ("--output", "", "1+1")):
        stderr = io.StringIO()
        with patch.dict(os.environ, {"KX_RAW": "1"}, clear=True), patch(
            "ckite.run"
        ) as run, patch("ckite.sys.stderr", stderr):
            try:
                ckite.main(list(args))
            except SystemExit as exc:
                assert exc.code == 2
            else:
                raise AssertionError("raw mode must reject --output")
        run.assert_not_called()

    with patch.dict(os.environ, {"KX_OUT_FORMAT": "common"}, clear=True), patch(
        "ckite.sys.stderr", io.StringIO()
    ):
        try:
            ckite.main(["1+1"])
        except SystemExit as exc:
            assert exc.code == 2
        else:
            raise AssertionError("expected invalid KX_OUT_FORMAT to fail")

def check_cli_output_format_contract():
    class BinaryStdout:
        def __init__(self):
            self.buffer = io.BytesIO()

        def write(self, value):
            return self.buffer.write(value.encode("utf-8"))

    response = qsql_classified(2)
    for value in (None, "", "  "):
        env = {"KX_MODE": "qsql", "PRINTS": "0"}
        if value is not None:
            env["KX_OUT_FORMAT"] = value
        stdout = BinaryStdout()
        calls = []
        with patch.dict(os.environ, env, clear=True), patch(
            "ckite.run", return_value=response
        ) as run, patch("ckite.wrap_classification_query_mapped", return_value=("wrapped", None)), patch(
            "ckite.render_with_ckidl",
            side_effect=lambda envelope: calls.append(envelope) or "pretty-result\n",
        ), patch("ckite.sys.stdout", stdout):
            assert ckite.main(["1+1"]) == 0
        run.assert_called_once_with("wrapped", 55.0, None)
        assert stdout.buffer.getvalue() == b"pretty-result\n"
        assert calls[0]["output_format"] == "pretty"

    for output_format in ("pretty", "csv", "json", "yaml"):
        stdout = BinaryStdout()
        calls = []
        env = {"KX_MODE": "qsql", "KX_OUT_FORMAT": f" {output_format.upper()} "}
        if output_format == "csv":
            env["KX_CSV_SEPARATOR"] = ";"
        with patch.dict(os.environ, env, clear=True), patch(
            "ckite.run", return_value=response
        ), patch("ckite.wrap_classification_query_mapped", return_value=("wrapped", None)), patch(
            "ckite.render_with_ckidl",
            side_effect=lambda envelope: calls.append(envelope) or "rendered\n",
        ), patch("ckite.sys.stdout", stdout):
            assert ckite.main(["1+1"]) == 0
        assert stdout.buffer.getvalue() == b"rendered\n"
        envelope = calls[0]
        assert envelope["output_format"] == output_format
        assert envelope["response"] == {"value": 2, "alias_type": "atomic", "table_schema": -7}
        assert envelope.get("csv_separator") == (";" if output_format == "csv" else None)

    failure = encoded({"header": {"rc": 10, "ai": "query failed"}})
    for output_format in ("pretty", "json", "yaml", "csv"):
        stderr = io.StringIO()
        renderer = Mock()
        env = {"KX_MODE": "qsql", "KX_OUT_FORMAT": output_format}
        with patch.dict(os.environ, env, clear=True), patch(
            "ckite.run", return_value=failure
        ), patch("ckite.wrap_classification_query_mapped", return_value=("wrapped", None)), patch(
            "ckite.render_with_ckidl", renderer
        ), patch("ckite.sys.stderr", stderr):
            assert ckite.main(["1+1"]) == 1
        renderer.assert_not_called()
        assert_envelope(
            stderr.getvalue().encode("utf-8"),
            "qsql",
            "execution",
            False,
            failure,
            {"kind": "api", "message": "API: query failed"},
            output_format,
            "," if output_format == "csv" else None,
        )

    for invalid in ("common", "raw", "xml"):
        stderr = io.StringIO()
        with patch.dict(os.environ, {"KX_OUT_FORMAT": invalid}, clear=True), patch(
            "ckite.run"
        ) as run, patch("ckite.sys.stderr", stderr):
            try:
                ckite.main(["1+1"])
            except SystemExit as exc:
                assert exc.code == 2
            else:
                raise AssertionError(f"expected invalid KX_OUT_FORMAT={invalid!r} to fail")
        run.assert_not_called()

    for invalid_separator in ("ab", "\n", '"'):
        with patch.dict(
            os.environ,
            {"KX_OUT_FORMAT": "csv", "KX_CSV_SEPARATOR": invalid_separator},
            clear=True,
        ), patch("ckite.run") as run, patch("ckite.sys.stderr", io.StringIO()):
            try:
                ckite.main(["1+1"])
            except SystemExit as exc:
                assert exc.code == 2
            else:
                raise AssertionError("expected invalid KX_CSV_SEPARATOR to fail")
        run.assert_not_called()

    with patch.dict(os.environ, {"KX_RAW": " 1", "KX_OUT_FORMAT": "invalid"}, clear=True), patch(
        "ckite.run"
    ) as run, patch("ckite.sys.stderr", io.StringIO()):
        try:
            ckite.main(["1+1"])
        except SystemExit as exc:
            assert exc.code == 2
        else:
            raise AssertionError("KX_RAW must match exactly 1")
    run.assert_not_called()

    for output_format in ("pretty",):
        with patch.dict(os.environ, {"KX_OUT_FORMAT": output_format}, clear=True), patch(
            "ckite.run"
        ) as run, patch("ckite.sys.stderr", io.StringIO()):
            try:
                ckite.main(["--output", "result.txt", "1+1"])
            except SystemExit as exc:
                assert exc.code == 2
            else:
                raise AssertionError(f"--output should be rejected with {output_format}")
        run.assert_not_called()

def check_cli_file_mode_contract():
    class BinaryStdout:
        def __init__(self):
            self.buffer = io.BytesIO()

        def write(self, value):
            return self.buffer.write(value.encode("utf-8"))

    content = 'select from t\r\n/ comment: ñ\r\n'
    with tempfile.TemporaryDirectory() as directory:
        path = os.path.join(directory, "query.q")
        with open(path, "wb") as query_file:
            query_file.write(content.encode("utf-8"))
        assert ckite.read_query_file(path) == content

        success = encoded({"header": {"rc": 0, "auditID": "test"}, "payload": "not-rendered"})
        stdout, stderr = BinaryStdout(), io.StringIO()
        with patch.dict(os.environ, {"KX_MODE": "qsql", "PRINTS": "0"}, clear=True), patch(
            "ckite.run", return_value=success
        ) as run, patch("ckite.wrap_classification_query_mapped", return_value=("wrapped", None)) as wrap, patch(
            "ckite.render_with_ckidl"
        ) as render, patch("ckite.sys.stdout", stdout), patch("ckite.sys.stderr", stderr):
            assert ckite.main(["--file", path]) == 0
        run.assert_called_once_with(content, 55.0, None)
        wrap.assert_not_called()
        render.assert_not_called()
        assert stdout.buffer.getvalue() == b"Loaded\n"
        assert stderr.getvalue() == ""

        stdout, stderr = BinaryStdout(), io.StringIO()
        with patch.dict(os.environ, {"KX_MODE": "qsql", "Q_FILE": "1", "PRINTS": "0"}, clear=True), patch(
            "ckite.run", return_value=success
        ) as run, patch("ckite.wrap_classification_query_mapped", return_value=("wrapped", None)) as wrap, patch(
            "ckite.sys.stdout", stdout
        ), patch("ckite.sys.stderr", stderr):
            assert ckite.main([path]) == 0
        run.assert_called_once_with(content, 55.0, None)
        wrap.assert_not_called()
        assert stdout.buffer.getvalue() == b"Loaded\n"
        assert stderr.getvalue() == ""

        for bad_content in (b"", b" \r\n", b"\xff"):
            bad_path = os.path.join(directory, "invalid.q")
            with open(bad_path, "wb") as query_file:
                query_file.write(bad_content)
            with patch.dict(os.environ, {"KX_MODE": "qsql"}, clear=True), patch(
                "ckite.run"
            ) as run, patch("ckite.sys.stderr", io.StringIO()):
                try:
                    ckite.main(["--file", bad_path])
                except SystemExit as exc:
                    assert exc.code == 2
                else:
                    raise AssertionError("invalid or empty QSQL file should fail as usage")
            run.assert_not_called()

    with patch.dict(os.environ, {"KX_MODE": "qsql"}, clear=True):
        try:
            ckite.read_query_file("/path/that/does/not/exist")
        except CKIError:
            pass
        else:
            raise AssertionError("missing QSQL file should fail")

    failure = encoded({"header": {"rc": 10, "ai": "query failed"}, "payload": []})
    stdout, stderr = BinaryStdout(), io.StringIO()
    with patch.dict(os.environ, {"KX_MODE": "qsql"}, clear=True), patch(
        "ckite.read_query_file", return_value=content
    ), patch("ckite.run", return_value=failure), patch("ckite.wrap_classification_query_mapped", return_value=("wrapped", None)) as wrap, patch(
        "ckite.sys.stdout", stdout
    ), patch("ckite.sys.stderr", stderr):
        assert ckite.main(["--file", "ignored.q"]) == 1
    wrap.assert_not_called()
    assert stdout.buffer.getvalue() == b""
    assert stderr.getvalue() == render_error(
        {"success": False, "error": {"kind": "api", "message": "API: query failed"}}
    )

    for exc, kind, stage in (
        (CKIError("HTTP 400: POST servicegateway/qe/kxi/qsql", failure, stage="execution", kind="http"), "http", "execution"),
        (CKIError("POST servicegateway/qe/kxi/qsql: connection reset", stage="execution", kind="transport"), "transport", "execution"),
        (CKIError("falta la variable de entorno KX_TOKEN", stage="setup", kind="configuration"), "configuration", "setup"),
    ):
        stdout, stderr = BinaryStdout(), io.StringIO()
        with patch.dict(os.environ, {"KX_MODE": "qsql"}, clear=True), patch(
            "ckite.read_query_file", return_value=content
        ), patch("ckite.run", side_effect=exc), patch("ckite.sys.stdout", stdout), patch(
            "ckite.sys.stderr", stderr
        ):
            assert ckite.main(["--file", "ignored.q"]) == 1
        assert stdout.buffer.getvalue() == b""
        expected_error = ckite.error_value(exc, "qsql")
        assert expected_error["kind"] == kind
        assert stderr.getvalue() == render_error({"success": False, "error": expected_error})

    incompatible = (
        ({"KX_MODE": "scratchpad"}, ["--file", "query.q"]),
        ({"KX_MODE": "qsql", "KX_RAW": "1"}, ["--file", "query.q"]),
        ({"KX_MODE": "qsql", "KX_OUT_FORMAT": "json"}, ["--file", "query.q"]),
        ({"KX_MODE": "qsql", "KX_OUT_FORMAT": "csv"}, ["--file", "query.q"]),
        ({"KX_MODE": "qsql"}, ["--file", "query.q", "1+1"]),
        ({"KX_MODE": "qsql", "Q_FILE": "yes"}, ["query.q"]),
        ({"KX_MODE": "qsql", "Q_FILE": "1"}, []),
        ({"KX_MODE": "qsql", "Q_FILE": "1"}, ["--output", "out.json", "query.q"]),
        ({"KX_MODE": "qsql", "Q_FILE": "1"}, ["available", "daps"]),
    )
    for env, args in incompatible:
        with patch.dict(os.environ, env, clear=True), patch("ckite.run") as run, patch(
            "ckite.sys.stderr", io.StringIO()
        ):
            try:
                ckite.main(args)
            except SystemExit as exc:
                assert exc.code == 2
            else:
                raise AssertionError(f"file mode should reject {env!r} with {args!r}")
        run.assert_not_called()


def check_cli_response_status_contract():
    class BinaryStdout:
        def __init__(self):
            self.buffer = io.BytesIO()

        def write(self, value):
            return self.buffer.write(value.encode("utf-8"))

    cases = (
        ("qsql", qsql_classified(2), 0, None),
        ("qsql", b'{"header":{"rc":10,"ai":"query failed"},"payload":[]}', 1, "query failed"),
        ("qsql", b'{"header":{"rc":10,"ai":"query failed (retry)"},"payload":[]}', 1, "query failed (retry)"),
        ("qsql", b'{"header":{"rc":"0"}}', 1, None),
        ("qsql", b'{"header":{"rc":false}}', 1, None),
        ("qsql", b"[]", 1, None),
        ("qsql", b"not JSON", 1, None),
        ("qsql", b"\\xff", 1, None),
        ("scratchpad", scratchpad_classified(2), 0, None),
        ("scratchpad", b'{"error":true,"errorMsg":"q failed","data":null,"stacktrace":[]}', 1, "q failed"),
        ("scratchpad", b'{"error":true,"errorMsg":"bad syntax","data":null,"stacktrace":[]}', 1, "bad syntax"),
        ("scratchpad", b'{"error":null}', 1, None),
        ("scratchpad", b'{"data":"1"}', 1, None),
        ("scratchpad", b"[]", 1, None),
        ("scratchpad", b"not JSON", 1, None),
    )
    for mode, response, expected_code, diagnostic in cases:
        stdout = BinaryStdout()
        stderr = io.StringIO()
        renderer = Mock(return_value="rendered\n")
        with patch.dict(os.environ, {"KX_MODE": mode}, clear=True), patch(
            "ckite.run", return_value=response
        ), patch("ckite.run_scratchpad", return_value=response), patch(
            "ckite.wrap_classification_query_mapped", return_value=("wrapped", None)
        ), patch("ckite.render_with_ckidl", renderer), patch(
            "ckite.sys.stdout", stdout
        ), patch("ckite.sys.stderr", stderr):
            assert ckite.main(["1+1"]) == expected_code
        if expected_code == 0:
            assert stdout.buffer.getvalue() == b"rendered\n"
            assert stderr.getvalue() == ""
            renderer.assert_called_once()
            envelope = renderer.call_args.args[0]
            assert envelope["response"]["value"] == (2 if mode == "qsql" else "2")
            assert envelope["response"]["alias_type"] == "atomic"
        else:
            assert stdout.buffer.getvalue() == b""
            renderer.assert_not_called()
            if diagnostic in ("query failed", "q failed"):
                expected_error = {"kind": "api", "message": "API: query failed"}
            elif diagnostic:
                expected_error = {"kind": "api", "message": f"API: (unexpected) {diagnostic}"}
            else:
                expected_error = {"kind": "api", "message": "API: respuesta inválida"}
            assert_envelope(
                stderr.getvalue().encode("utf-8"), mode, "execution", False, response, expected_error
            )

    stdout = BinaryStdout()
    stderr = io.StringIO()
    renderer = Mock()
    with patch.dict(os.environ, {"KX_MODE": "qsql", "KX_OUT_FORMAT": "json"}, clear=True), patch(
        "ckite.run", return_value=encoded({"header": {"rc": 0}, "payload": 42})
    ), patch("ckite.wrap_classification_query_mapped", return_value=("wrapped", None)), patch(
        "ckite.render_with_ckidl", renderer
    ), patch("ckite.sys.stdout", stdout), patch("ckite.sys.stderr", stderr):
        assert ckite.main(["1+1"]) == 1
    assert stdout.buffer.getvalue() == b""
    renderer.assert_not_called()
    error = json.loads(stderr.getvalue())
    assert error["stage"] == "execution"
    assert error["success"] is False
    assert error["error"]["kind"] == "api"

def check_source_extra_info_contract():
    header = {
        "auditID": "audit-id",
        "corr": "corr-id",
        "logCorr": "log-corr-id",
        "rcvTS": "received-at",
        "http": 200,
        "api": "qsql",
        "rc": 10,
        "ac": "error-code",
    }
    base_qsql_info = {key: value for key, value in header.items() if key not in ("rc", "ac")}
    assert ckite.source_extra_info({"header": header}, "qsql", True) == base_qsql_info
    assert ckite.source_extra_info({"header": header}, "qsql", False) == header

    memory = {"limit": 100, "used": 20, "heap": 30, "other": "ignored"}
    scratchpad = {
        "sessionID": "session-id",
        "memory": memory,
        "stacktrace": ["frame"],
    }
    base_scratchpad_info = {
        "sessionID": "session-id",
        "memory": {"limit": 100, "used": 20, "heap": 30},
    }
    assert ckite.source_extra_info(scratchpad, "scratchpad", True) == base_scratchpad_info
    assert ckite.source_extra_info(scratchpad, "scratchpad", False) == {
        **base_scratchpad_info,
        "stacktrace": ["frame"],
    }

    assert ckite.source_extra_info(None, "qsql", False) == {
        **{key: None for key in ("auditID", "corr", "logCorr", "rcvTS", "http", "api")},
        "rc": None,
        "ac": None,
    }
    assert ckite.source_extra_info(None, "scratchpad", False) == {
        "sessionID": None,
        "memory": {"limit": None, "used": None, "heap": None},
        "stacktrace": None,
    }


def check_cli_http_error_body_contract():
    class BinaryStdout:
        def __init__(self):
            self.buffer = io.BytesIO()

        def write(self, value):
            return self.buffer.write(value.encode("utf-8"))

    class BinaryStderr:
        def __init__(self):
            self.text = io.StringIO()
            self.buffer = io.BytesIO()

        def write(self, value):
            return self.text.write(value)

        def flush(self):
            pass

    cases = (
        (
            "qsql",
            CKIError("HTTP 400: POST servicegateway/qe/kxi/qsql", b'{"header":{"rc":10,"ai":"query failed"},"payload":[]}', stage="execution", kind="http"),
            "query failed",
        ),
        (
            "scratchpad",
            CKIError("HTTP 400: POST scratchpadmanager/scratchpad/display", b'{"error":true,"errorMsg":"q failed","data":null}', stage="execution", kind="http"),
            "q failed",
        ),
        (
            "qsql",
            CKIError("HTTP 400: POST servicegateway/qe/kxi/qsql", b'{"header":{"rc":10,"ai":"bad syntax"},"payload":[]}', stage="execution", kind="http"),
            "bad syntax",
        ),
        (
            "qsql",
            CKITimeout("TIMEOUT: 1s at https://kx.dev.example::demo-asm-hdb", b'{"header":{"ai":"Request timed out, timeout=1s"},"payload":[]}', stage="execution"),
            "Request timed out, timeout=1s",
        ),
    )
    for mode, error, diagnostic in cases:
        stdout = BinaryStdout()
        stderr = BinaryStderr()
        with patch.dict(os.environ, {"KX_MODE": mode, "KX_OUT_FORMAT": "json"}, clear=True), patch(
            "ckite.run", side_effect=error
        ), patch("ckite.run_scratchpad", side_effect=error), patch(
            "ckite.sys.stdout", stdout
        ), patch("ckite.sys.stderr", stderr):
            assert ckite.main(["1+1"]) == 1
        assert stdout.buffer.getvalue() == b""
        assert stderr.text.getvalue() == ""
        if isinstance(error, CKITimeout):
            expected_error = {"kind": "timeout", "message": str(error)}
        else:
            api_message = "API: query failed" if diagnostic in ("query failed", "q failed") else f"API: (unexpected) {diagnostic}"
            expected_error = {"kind": "http", "message": f"{error}: {api_message}"}
        envelope = assert_envelope(
            stderr.buffer.getvalue(), mode, "execution", False, error.response_body, expected_error, "json"
        )
        if isinstance(error, CKITimeout):
            assert diagnostic not in envelope["error"]["message"]


def check_cli_discovery_error_body_contract():
    class BinaryStdout:
        def __init__(self):
            self.buffer = io.BytesIO()

        def write(self, value):
            return self.buffer.write(value.encode("utf-8"))

    class BinaryStderr:
        def __init__(self):
            self.text = io.StringIO()
            self.buffer = io.BytesIO()

        def write(self, value):
            return self.text.write(value)

        def flush(self):
            pass

    qsql_env = {**KX_ENV, "KX_MODE": "qsql", "KX_OUT_FORMAT": "json"}
    scratchpad_env = {
        "KX_HOST": KX_ENV["KX_HOST"],
        "KX_TOKEN": token_with_username("test-user"),
        "KX_MODE": "scratchpad",
        "KX_OUT_FORMAT": "json",
    }
    version = encoded({"version": "insights-1.20.1"})
    qe_enabled = encoded({"queryEnvironmentsEnabled": True})
    cases = (
        (qsql_env, [b"bad controller body"], b"bad controller body", "respuesta JSON inválida de GET kxicontroller/config"),
        (qsql_env, [encoded([])], encoded([]), "respuesta inválida de GET kxicontroller/config"),
        (qsql_env, [encoded({"version": "unknown"})], encoded({"version": "unknown"}), "no se pudo leer la versión del host: 'unknown'"),
        (qsql_env, [encoded({"version": "insights-1.17.9"})], encoded({"version": "insights-1.17.9"}), "este componente requiere un host >=1.18"),
        (qsql_env, [version, b"bad api config body"], b"bad api config body", "respuesta JSON inválida de GET api/config"),
        (qsql_env, [version, encoded({"queryEnvironmentsEnabled": False})], encoded({"queryEnvironmentsEnabled": False}), "este componente requiere queryEnvironmentsEnabled=true en KX_HOST"),
        (qsql_env, [version, qe_enabled, b"bad metadata body"], b"bad metadata body", "respuesta JSON inválida de POST metadata"),
        (qsql_env, [version, qe_enabled, encoded({"payload": {}})], encoded({"payload": {}}), "respuesta de metadata inválida: falta payload.dap[]"),
        (scratchpad_env, [b"bad controller body"], b"bad controller body", "respuesta JSON inválida de GET kxicontroller/config"),
        (scratchpad_env, [encoded({"version": "insights-1.17.9"})], encoded({"version": "insights-1.17.9"}), "este componente requiere un host >=1.18"),
    )
    for env, bodies, expected_body, diagnostic in cases:
        calls = []
        stdout = BinaryStdout()
        stderr = BinaryStderr()
        with patch.dict(os.environ, env, clear=True), patch(
            "ckite.urlopen", side_effect=fake_urlopen(bodies, calls)
        ), patch("ckite.sys.stdout", stdout), patch("ckite.sys.stderr", stderr):
            assert ckite.main(["1+1"]) == 1
        assert stdout.buffer.getvalue() == b""
        assert stderr.text.getvalue() == ""
        if diagnostic.startswith("este componente requiere"):
            error = {"kind": "configuration", "message": f"CONFIGURATION: {diagnostic}"}
        elif diagnostic.startswith("respuesta JSON inválida"):
            error = {"kind": "api", "message": "API: respuesta inválida"}
        else:
            error = {"kind": "api", "message": f"API: (unexpected) {diagnostic}"}
        assert_envelope(
            stderr.buffer.getvalue(), env["KX_MODE"], "discovery", False, expected_body, error, "json"
        )


def check_cli_no_response_failure_contract():
    class BinaryStdout:
        def __init__(self):
            self.buffer = io.BytesIO()

        def write(self, value):
            return self.buffer.write(value.encode("utf-8"))

    for mode in ("qsql", "scratchpad"):
        stdout = BinaryStdout()
        stderr = io.StringIO()
        with patch.dict(os.environ, {"KX_MODE": mode}, clear=True), patch(
            "ckite.sys.stdout", stdout
        ), patch("ckite.sys.stderr", stderr):
            assert ckite.main(["1+1"]) == 1
        assert stdout.buffer.getvalue() == b""
        assert_envelope(
            stderr.getvalue().encode("ascii"),
            mode,
            "setup",
            False,
            None,
            {"kind": "configuration", "message": "CONFIGURATION: missing KX_HOST"},
        )

    for mode in ("qsql", "scratchpad"):
        for error, expected_error in (
            (
                CKITimeout("TIMEOUT: 1s at https://kx.dev.example::target", stage="execution"),
                {"kind": "timeout", "message": "TIMEOUT: 1s at https://kx.dev.example::target"},
            ),
            (
                CKIError("GET kxicontroller/config: connection reset", stage="discovery", kind="transport"),
                {"kind": "transport", "message": "TRANSPORT: GET kxicontroller/config: connection reset"},
            ),
            (
                CKIError("HTTP 502: POST servicegateway/qe/kxi/qsql", b"", stage="execution", kind="http"),
                {"kind": "http", "message": "HTTP 502: POST servicegateway/qe/kxi/qsql"},
            ),
        ):
            stdout = BinaryStdout()
            stderr = io.StringIO()
            with patch.dict(os.environ, {"KX_MODE": mode}, clear=True), patch(
                "ckite.run", side_effect=error
            ), patch("ckite.run_scratchpad", side_effect=error), patch(
                "ckite.sys.stdout", stdout
            ), patch("ckite.sys.stderr", stderr):
                assert ckite.main(["1+1"]) == 1
            assert stdout.buffer.getvalue() == b""
            assert_envelope(
                stderr.getvalue().encode("ascii"), mode, error.stage, False, error.response_body, expected_error
            )


def check_cli_contract():
    class BinaryStdout:
        def __init__(self):
            self.buffer = io.BytesIO()

        def write(self, value):
            return self.buffer.write(value.encode("utf-8"))

    class TextStdin(io.StringIO):
        def isatty(self):
            return False

    qsql_response = qsql_classified(1)
    scratchpad_response = scratchpad_classified(1)
    env = {
        "KX_TIMEOUT": "12.5",
        "KX_CLIENT_TIMEOUT": "20",
        "KX_MODE": "qsql",
        "KX_OUT_FORMAT": "pretty",
    }
    for mode_env in ({}, {"KX_MODE": ""}, {"KX_MODE": "  "}):
        stdout = BinaryStdout()
        renderer = Mock(return_value="rendered\n")
        with patch.dict(
            os.environ,
            {"KX_TIMEOUT": "12.5", "KX_CLIENT_TIMEOUT": "20", **mode_env},
            clear=True,
        ), patch("ckite.run_scratchpad", return_value=scratchpad_response) as run_scratchpad, patch(
            "ckite.wrap_classification_query_mapped", return_value=("wrapped", None)
        ), patch("ckite.render_with_ckidl", renderer), patch("ckite.sys.stdout", stdout):
            assert ckite.main(["1+1"]) == 0
            assert run_scratchpad.call_args.args == ("wrapped", 12.5, 20.0)
            assert run_scratchpad.call_args.kwargs == {"return_format": "text"}
            assert stdout.buffer.getvalue() == b"rendered\n"

    stdout = BinaryStdout()
    renderer = Mock(return_value="rendered\n")
    with patch.dict(os.environ, env), patch(
        "ckite.run", return_value=qsql_response
    ) as run, patch("ckite.wrap_classification_query_mapped", return_value=("wrapped", None)), patch(
        "ckite.render_with_ckidl", renderer
    ), patch("ckite.sys.stdout", stdout):
        assert ckite.main(["1+1"]) == 0
        assert run.call_args.args == ("wrapped", 12.5, 20.0)
        assert stdout.buffer.getvalue() == b"rendered\n"

    stdout = BinaryStdout()
    renderer = Mock(return_value="rendered\n")
    with patch.dict(os.environ, env), patch(
        "ckite.run", return_value=qsql_response
    ) as run, patch("ckite.wrap_classification_query_mapped", return_value=("wrapped", None)), patch(
        "ckite.render_with_ckidl", renderer
    ), patch("ckite.sys.stdout", stdout):
        assert ckite.main(["--timeout", "8", "--client-timeout", "10", "1+1"]) == 0
        assert run.call_args.args == ("wrapped", 8.0, 10.0)
        assert stdout.buffer.getvalue() == b"rendered\n"

    with patch.dict(os.environ, env), patch("ckite.sys.stderr", io.StringIO()):
        try:
            ckite.main(["--scratchpad", "1+1"])
        except SystemExit as exc:
            assert exc.code == 2
        else:
            raise AssertionError("--scratchpad must not be accepted")

    scratchpad_env = {**env, "KX_MODE": "scratchpad"}
    stdout = BinaryStdout()
    renderer = Mock(return_value="rendered\n")
    with patch.dict(os.environ, scratchpad_env), patch(
        "ckite.run_scratchpad", return_value=scratchpad_response
    ) as run_scratchpad, patch("ckite.run") as run_qsql, patch(
        "ckite.wrap_classification_query_mapped", return_value=("wrapped", None)
    ), patch("ckite.render_with_ckidl", renderer), patch("ckite.sys.stdout", stdout):
        assert ckite.main(["1+1"]) == 0
        assert run_scratchpad.call_args.args == ("wrapped", 12.5, 20.0)
        assert run_scratchpad.call_args.kwargs == {"return_format": "text"}
        run_qsql.assert_not_called()
        assert stdout.buffer.getvalue() == b"rendered\n"

    with patch.dict(os.environ, {"KX_MODE": "local"}, clear=True), patch(
        "ckite.sys.stderr", io.StringIO()
    ):
        try:
            ckite.main(["1+1"])
        except SystemExit as exc:
            assert exc.code == 2
        else:
            raise AssertionError("expected invalid KX_MODE to fail")

    stdin = TextStdin(" 1+1\n")
    stdout = BinaryStdout()
    renderer = Mock(return_value="rendered\n")
    with patch.dict(os.environ, env), patch(
        "ckite.run", return_value=qsql_response
    ) as run, patch("ckite.wrap_classification_query_mapped", return_value=("wrapped", None)), patch(
        "ckite.render_with_ckidl", renderer
    ), patch("ckite.sys.stdin", stdin), patch("ckite.sys.stdout", stdout):
        assert ckite.main([]) == 0
        assert run.call_args.args == ("wrapped", 12.5, 20.0)
        assert stdout.buffer.getvalue() == b"rendered\n"

def check_classification_wrapper_contract():
    assert "all children in `atomic`simple_list`simple_dict`semi_simple_dict" in ckite.CLASSIFICATION_HELPERS
    assert "schema:type v;" in ckite.CLASSIFICATION_HELPERS
    assert "schema:(`$string each key v)!(type each value v)" in ckite.CLASSIFICATION_HELPERS
    table = '([] col_1: til 2; col_2: ("row 1"; "row 2") )'
    with patch("ckite.uuid.uuid4", return_value=type("ID", (), {"hex": "123456789abc"})()):
        wrapped = ckite.wrap_classification_query(table)
    namespace = ".ckidl_123456789abc"
    expected_helpers = ckite.CLASSIFICATION_HELPERS.replace(".ckidl_", namespace).replace("\n", " ")
    assert wrapped.startswith(expected_helpers + "; ")
    assert "\n" not in wrapped
    assert wrapped.endswith(f"{namespace}.check_format[{table}]")

    query = 'a: ([] col_1: til 2; col_2: ("row 1"; "row 2")); a'
    prefix, expression = ckite.split_last_q_expression(query)
    assert expression == "a"
    assert prefix == 'a: ([] col_1: til 2; col_2: ("row 1"; "row 2"))'
    assert ckite.split_last_q_expression('a: "semi;colon"; a') == ('a: "semi;colon"', "a")

    # Fixture locks the mixed semi-dict wrapper; classification is still a live-test TODO.
    mixed_dict = '`a`b!(1;`x`y!2 3)'
    with patch("ckite.uuid.uuid4", return_value=type("ID", (), {"hex": "fedcba987654"})()):
        mixed_wrapper = ckite.wrap_classification_query(mixed_dict)
    assert mixed_wrapper.endswith(".ckidl_fedcba987654.check_format[" + mixed_dict + "]")
    assert "all children in `atomic`simple_list`simple_dict`semi_simple_dict" in ckite.CLASSIFICATION_HELPERS

    with patch("builtins.__import__", side_effect=ImportError):
        fallback_wrapper, query_map = ckite.wrap_classification_query_mapped("1+1", "fallback")
    assert fallback_wrapper.endswith(".ckidl_fallback.check_format[1+1]")
    assert query_map is None

    cases = backtrace_fixture("cases.json")
    queries = [
        (case["query"], case["suffix"])
        for name, case in cases.items()
        if not name.startswith("_") and case.get("suffix") is not None
    ]
    queries.extend(
        (
            ("  a:1;\r\nb:`x;\r\na+b;  ", "mapped"),
            ("{[x]\r\n x+1\r\n} 2", "multiline-expression"),
        )
    )
    for query, suffix in queries:
        mapped_wrapper, query_map = ckite.wrap_classification_query_mapped(query, suffix)
        assert query_map.wrapped == mapped_wrapper
        assert query_map.original == query
        assert query_map.segments
        for wrapped_start, original_start, length in query_map.segments:
            mapped_text = query[original_start : original_start + length]
            mapped_text = mapped_text.replace("\r", " ").replace("\n", " ")
            assert mapped_wrapper[wrapped_start : wrapped_start + length] == mapped_text
            for offset in range(length):
                assert query_map.to_original(wrapped_start + offset) == original_start + offset


def check_backtrace_fetch_contract():
    logs = backtrace_fixture("qsql_lambda_raw_logs.json")
    calls = []
    with patch("ckite.urlopen", fake_urlopen([encoded(logs)], calls)):
        result = ckite.fetch_backtrace_log("https://kx.example", "token", "corr +/id")
    assert result == logs
    assert len(calls) == 1
    req, timeout = calls[0]
    assert req.get_method() == "GET"
    assert req.get_header("Authorization") == "Bearer token"
    assert timeout == 4.0
    query = parse_qs(urlsplit(req.full_url).query)
    assert query == {"corr": ["corr +/id"], "sinceSeconds": ["300"], "search": ["Backtrace"]}

    with patch("ckite.request", return_value=encoded([])) as request_mock, patch(
        "ckite.time.sleep"
    ):
        assert ckite.fetch_backtrace_log("https://kx.example", "token", "corr") is None
    assert request_mock.call_count == 3

    failure = CKIError("HTTP 403: GET observe/v1/logs", b"denied", stage="execution", kind="http")
    with patch("ckite.request", side_effect=failure) as request_mock:
        assert ckite.fetch_backtrace_log("https://kx.example", "token", "corr") is None
    request_mock.assert_called_once()

    # Logs published late: the first attempt is empty, the retry brings the backtrace.
    with patch("ckite.request", side_effect=[encoded([]), encoded(logs)]) as request_mock, patch(
        "ckite.time.sleep"
    ) as sleep_mock:
        assert ckite.fetch_backtrace_log("https://kx.example", "token", "corr") == logs
    assert request_mock.call_count == 2
    sleep_mock.assert_called_once()

    # Total budget: every attempt gets only the remaining time and no attempt starts once spent.
    clock = iter([0.0, 0.0, 3.9, 4.1, 4.1, 5.0])
    with patch("ckite.time.monotonic", side_effect=lambda: next(clock)), patch(
        "ckite.request", return_value=encoded([])
    ) as request_mock, patch("ckite.time.sleep"):
        assert ckite.fetch_backtrace_log("https://kx.example", "token", "corr", budget=5.0) is None
    timeouts = [round(call.args[4], 6) for call in request_mock.call_args_list]
    assert timeouts == [4.0, 0.9], timeouts


def check_backtrace_caret_end_to_end_with_crlf_and_trailing_separator():
    query = "  a:1;\r\nb:`x;\r\na+b;  "
    wrapped, query_map = ckite.wrap_classification_query_mapped(query, "mapped")
    error_at = wrapped.rindex("a+b") + 1
    stacktrace = [{"name": "", "isNested": False, "text": [wrapped[:error_at], wrapped[error_at:]]}]
    backtrace = ckibt.build_backtrace(
        ckibt.frames_from_scratchpad(stacktrace), query_map, "scratchpad_stacktrace"
    )
    assert backtrace["frames"] == [{"name": "", "code": query, "caret": query.index("a+b") + 1}]
    assert ".ckidl_" not in backtrace["text"]


@patch(
    "ckite.CLASSIFICATION_HELPERS",
    (BACKTRACE_FIXTURES / "helpers.q").read_text(encoding="utf-8").rstrip("\n"),
)
def check_backtrace_main_fixture_contract():
    cases = backtrace_fixture("cases.json")
    for name, case in cases.items():
        if name.startswith("_"):
            continue
        body = (
            (BACKTRACE_FIXTURES / case["response"]).read_bytes()
            if "response" in case
            else encoded(fixture_api_response(case))
        )
        mode = case["mode"]
        if mode == "scratchpad" and case.get("suffix") is None:
            # KX_RAW must preserve the API bytes and skip envelope integration.
            stdout = CapturedStdout()
            with patch.dict(
                os.environ,
                {"KX_MODE": mode, "KX_RAW": "1"},
                clear=True,
            ), patch("ckite.run_scratchpad", return_value=body), patch(
                "ckite.sys.stdout", stdout
            ), patch("ckite.sys.stderr", io.StringIO()):
                assert ckite.main([case["query"]]) == 1
            assert stdout.buffer.getvalue() == body
            continue

        logs = backtrace_fixture(case["logs"]) if mode == "qsql" else None
        if mode == "qsql":
            exc = CKIError(
                "HTTP 400: POST servicegateway/qe/kxi/qsql",
                body,
                stage="execution",
                kind="http",
            )
            run_patch = patch("ckite.run", side_effect=exc)
        else:
            run_patch = patch("ckite.run_scratchpad", return_value=body)
        stderr = io.StringIO()
        request_mock = Mock(return_value=encoded(logs)) if mode == "qsql" else Mock()
        suffix = case.get("suffix")
        args = [case["query"]] if suffix is not None else ["--file", "fixture.q"]
        env = {
            "KX_MODE": mode,
            "KX_HOST": "https://kx.example",
            "KX_TOKEN": "test-token",
            "KX_OUT_FORMAT": "pretty" if args[0] == "--file" else "json",
            "PRINTS": "0",  # the recorded frames come from queries without print marks
        }
        if suffix is not None:
            uuid_value = type("ID", (), {"hex": suffix})()
            uuid_patch = patch("ckite.uuid.uuid4", return_value=uuid_value)
        else:
            uuid_patch = patch("ckite.read_query_file", return_value=case["query"])
        with patch.dict(os.environ, env, clear=True), run_patch, uuid_patch, patch(
            "ckite.request", request_mock
        ), patch("ckite.sys.stderr", stderr):
            assert ckite.main(args) == 1
        if mode == "qsql":
            frames = ckibt.frames_from_dap_logs(logs)
            if suffix is not None:
                _, query_map = ckite.wrap_classification_query_mapped(case["query"], suffix)
            else:
                query_map = ckite.identity_query_map(case["query"])
            expected = ckibt.build_backtrace(frames, query_map, "observe_logs")
            request_mock.assert_called_once()
            path = request_mock.call_args.args[3]
            assert parse_qs(urlsplit(path).query)["corr"] == [fixture_api_response(case)["header"]["logCorr"]]
        else:
            frames = ckibt.frames_from_scratchpad(fixture_api_response(case)["stacktrace"])
            _, query_map = ckite.wrap_classification_query_mapped(case["query"], suffix)
            expected = ckibt.build_backtrace(frames, query_map, "scratchpad_stacktrace")

        if args[0] == "--file":
            expected_error = {**ckite.error_value(exc, mode), "backtrace": expected}
            assert stderr.getvalue() == render_error({"success": False, "error": expected_error}), name
            assert ".ckidl_" not in stderr.getvalue()
            continue

        envelope = json.loads(stderr.getvalue())
        assert envelope["success"] is False
        assert "backtrace" in envelope["error"], name
        backtrace = envelope["error"]["backtrace"]
        if mode == "scratchpad":
            assert envelope["source_extra_info"]["stacktrace"] == fixture_api_response(case)["stacktrace"]
        assert backtrace["origin"] == expected["origin"], name
        assert backtrace["frames"] == expected["frames"], name
        assert isinstance(backtrace["text"], str)
        assert ".ckidl_" not in backtrace["text"]


def check_backtrace_failure_isolation_contract():
    case = backtrace_fixture("cases.json")["qsql_lambda_raw"]
    api_response = fixture_api_response(case)
    body = encoded(api_response)
    logs = backtrace_fixture(case["logs"])
    error = CKIError(
        "HTTP 400: POST servicegateway/qe/kxi/qsql",
        body,
        stage="execution",
        kind="http",
    )
    env = {
        "KX_MODE": "qsql",
        "KX_HOST": "https://kx.example",
        "KX_TOKEN": "test-token",
        "KX_OUT_FORMAT": "pretty",
    }

    for log_response, expected_calls in (
        (encoded([]), 3),
        (CKIError("HTTP 403", b"denied", stage="execution", kind="http"), 1),
    ):
        stderr = io.StringIO()
        request_mock = (
            Mock(side_effect=log_response)
            if isinstance(log_response, Exception)
            else Mock(return_value=log_response)
        )
        with patch.dict(os.environ, env, clear=True), patch(
            "ckite.run", side_effect=error
        ), patch("ckite.read_query_file", return_value=case["query"]), patch(
            "ckite.request", request_mock
        ), patch("ckite.time.sleep"), patch("ckite.sys.stderr", stderr):
            assert ckite.main(["--file", "fixture.q"]) == 1
        expected_error = ckite.error_value(error, "qsql")
        assert stderr.getvalue() == render_error({"success": False, "error": expected_error})
        assert request_mock.call_count == expected_calls
        assert error.response_body == body

    stderr = io.StringIO()
    request_mock = Mock()
    with patch.dict(os.environ, {**env, "KX_BACKTRACE": "0"}, clear=True), patch(
        "ckite.run", side_effect=error
    ), patch("ckite.read_query_file", return_value=case["query"]), patch(
        "ckite.request", request_mock
    ), patch("ckite.sys.stderr", stderr):
        assert ckite.main(["--file", "fixture.q"]) == 1
    assert stderr.getvalue() == render_error(
        {"success": False, "error": ckite.error_value(error, "qsql")}
    )
    request_mock.assert_not_called()

    # Successful KX execution followed by classification/presentation failure has no q backtrace.
    original_error = {"kind": "presentation", "message": "PRESENTATION: invalid alias"}
    with patch("ckite.fetch_backtrace_log") as fetch:
        assert ckite.attach_backtrace(
            original_error, "qsql", {"header": {"rc": 0, "logCorr": "corr"}, "payload": []}
        ) == original_error
    fetch.assert_not_called()

    scratchpad_case = backtrace_fixture("cases.json")["scratchpad_nested_wrapped"]
    scratchpad_response = fixture_api_response(scratchpad_case)
    original_error = {"kind": "api", "message": "original failure"}
    with patch("ckibt.build_backtrace", side_effect=RuntimeError("broken renderer")):
        attached = ckite.attach_backtrace(
            original_error, "scratchpad", scratchpad_response, None
        )
    assert attached == original_error
    assert original_error == {"kind": "api", "message": "original failure"}
    with patch("builtins.__import__", side_effect=ImportError):
        assert ckite.attach_backtrace(
            original_error, "scratchpad", scratchpad_response, None
        ) == original_error

    # A --file response with rc!=0 uses the same writer and can attach raw QSQL frames.
    stderr = io.StringIO()
    request_mock = Mock(return_value=encoded(logs))
    writer = Mock(wraps=ckite.write_execution_error)
    with patch.dict(os.environ, env, clear=True), patch(
        "ckite.run", return_value=body
    ), patch("ckite.read_query_file", return_value=case["query"]), patch(
        "ckite.request", request_mock
    ), patch("ckite.write_execution_error", writer), patch("ckite.sys.stderr", stderr):
        assert ckite.main(["--file", "fixture.q"]) == 1
    expected_backtrace = ckibt.build_backtrace(
        ckibt.frames_from_dap_logs(logs), None, "observe_logs"
    )
    expected_error = {
        "kind": "api",
        "message": ckite.api_error_message(ckite.response_diagnostic(body, "qsql")),
        "backtrace": expected_backtrace,
    }
    assert writer.call_count == 1
    assert stderr.getvalue() == render_error({"success": False, "error": expected_error})
    assert "Backtrace:\n" + expected_backtrace["text"] in stderr.getvalue()


def check_classification_envelope_contract():
    schema = {"col_1": "j", "col_2": "C"}
    query_result = '+`col_1`col_2!(0 1;("row 1";"row 2"))'
    scratchpad_text = query_result + '\n`simple_table\n`col_1`col_2!(,"j";,"C")\n'
    api_response = {
        "error": False,
        "data": scratchpad_text,
        "sessionID": "session-id",
        "memory": {"limit": 100, "used": 20, "heap": 30},
    }
    envelope = ckite.classification_envelope(encoded(api_response), "scratchpad", "csv", ";")
    assert envelope["response"] == {
        "value": query_result,
        "alias_type": "simple_table",
        "table_schema": schema,
    }
    assert envelope["output_format"] == "csv"
    assert envelope["csv_separator"] == ";"

    multiline_value = '+`col!(,"line\\ninside")'
    multiline = multiline_value + '\n`simple_table\n`col!(,"C")\n'
    assert ckite.parse_scratchpad_triple(multiline, b"")[0] == multiline_value

    atomic = ckite.classification_envelope(
        encoded({"error": False, "data": "1\n`atomic\n-7h\n"}), "scratchpad", "pretty"
    )
    assert atomic["response"] == {"value": "1", "alias_type": "atomic", "table_schema": -7}

    list_q = "0 1 2"
    simple_list = ckite.classification_envelope(
        encoded({"error": False, "data": list_q + "\n`simple_list\n7h\n"}),
        "scratchpad",
        "json",
    )
    assert simple_list["response"] == {
        "value": list_q,
        "alias_type": "simple_list",
        "table_schema": 7,
    }

    dict_q = '`a`b`c`d!0 1 2 3'
    simple_dict = ckite.classification_envelope(
        encoded({
            "error": False,
            "data": dict_q + "\n`simple_dict\n`a`b`c`d!-7 -7 -7 -7h\n",
        }),
        "scratchpad",
        "json",
    )
    assert simple_dict["response"] == {
        "value": dict_q,
        "alias_type": "simple_dict",
        "table_schema": {"a": -7, "b": -7, "c": -7, "d": -7},
    }

    numeric_key_dict = ckite.classification_envelope(
        encoded({
            "error": False,
            "data": "1 2!3 4\n`simple_dict\n`1`2!-7 -7h\n",
        }),
        "scratchpad",
        "json",
    )
    assert numeric_key_dict["response"]["table_schema"] == {"1": -7, "2": -7}

    mixed_dict_q = '`a`b!(1;3 4)'
    mixed_dict = ckite.classification_envelope(
        encoded({
            "error": False,
            "data": mixed_dict_q + "\n`simple_dict\n`a`b!-7 7h\n",
        }),
        "scratchpad",
        "json",
    )
    assert mixed_dict["response"]["table_schema"] == {"a": -7, "b": 7}

    singleton_dict = ckite.classification_envelope(
        encoded({
            "error": False,
            "data": "(,`a)!,1\n`simple_dict\n(,`a)!,-7h\n",
        }),
        "scratchpad",
        "json",
    )
    assert singleton_dict["response"]["table_schema"] == {"a": -7}

    semi_q = '`a`b!(1;`x`y!2 3)'
    semi = ckite.classification_envelope(
        encoded({"error": False, "data": semi_q + "\n`semi_simple_dict\n99h\n"}),
        "scratchpad",
        "json",
    )
    assert semi["response"] == {
        "value": semi_q,
        "alias_type": "semi_simple_dict",
        "table_schema": 99,
    }

    for data, expected in (
        ('+(,`a)!,`long$()\n`simple_table\n(,`a)!,,"j"\n', ("+(,`a)!,`long$()", "simple_table", {"a": "j"})),
        ('+(,`s)!,()\n`simple_table\n(,`s)!,," "\n', ("+(,`s)!,()", "simple_table", {"s": " "})),
        ('"{x;\\n y}"\n`function\n100h\n', ('"{x;\\n y}"', "function", 100)),
    ):
        shaped = ckite.classification_envelope(encoded({"error": False, "data": data}), "scratchpad", "json")
        assert tuple(shaped["response"].values()) == expected

    for bad_data in (
        query_result + "\n`simple_table\n::\n",
        query_result + "\n`unknown\n::\n",
        query_result + "\n`simple_table\n`col_1`col_1!(,\"j\";,\"C\")\n",
        query_result + "\n`simple_table\nnot-a-dict\n",
        dict_q + "\n`simple_dict\n99h\n",
        dict_q + "\n`simple_dict\n`a`b!-7\n",
        "1\n`atomic\n::\n",
        "1\n`atomic\n::\nextra\n",
    ):
        try:
            ckite.classification_envelope(encoded({"error": False, "data": bad_data}), "scratchpad", "json")
        except CKIError:
            pass
        else:
            raise AssertionError("invalid Scratchpad text triple must fail closed")

    direct_rows = [{"col_1": "1", "col_2": '"row 1"'}]
    qsql_envelope = ckite.classification_envelope(
        qsql_classified(direct_rows, "simple_table", schema), "qsql", "csv"
    )
    assert qsql_envelope["response"]["value"] == direct_rows
    assert qsql_envelope["response"]["table_schema"] == schema

    value = {"nested": [1, 2], "scalar": 3}
    dict_schema = {"nested": 7, "scalar": -7}
    qsql_envelope = ckite.classification_envelope(
        qsql_classified(value, "simple_dict", dict_schema), "qsql", "json"
    )
    assert qsql_envelope["response"] == {
        "value": value,
        "alias_type": "simple_dict",
        "table_schema": dict_schema,
    }
    assert qsql_envelope["source"] == "qsql"

    simple_list = ckite.classification_envelope(
        qsql_classified([0, 1, 2], "simple_list", 7), "qsql", "json"
    )
    assert simple_list["response"]["table_schema"] == 7

    for invalid_schema in (None, "-7", True):
        try:
            ckite.classification_envelope(
                qsql_classified(2, "atomic", invalid_schema), "qsql", "pretty"
            )
        except CKIError:
            pass
        else:
            raise AssertionError("non-table table_schema must be an integer q type code")

    for invalid_schema in (99, {"a": "-7"}, {"a": True}):
        try:
            ckite.classification_envelope(
                qsql_classified({"a": 1}, "simple_dict", invalid_schema), "qsql", "json"
            )
        except CKIError:
            pass
        else:
            raise AssertionError("simple_dict table_schema must map entries to integer q types")


def check_cli_presentation_and_destination_contract():
    class BinaryStdout:
        def __init__(self):
            self.buffer = io.BytesIO()

        def write(self, value):
            return self.buffer.write(value.encode("utf-8"))

    body = qsql_classified(2)
    stdout = BinaryStdout()
    stderr = io.StringIO()
    renderer = Mock(return_value="rendered\n")
    with tempfile.TemporaryDirectory() as temp_dir:
        output_path = os.path.join(temp_dir, "out.csv")
        with patch.dict(os.environ, {"KX_MODE": "qsql", "KX_OUT_FORMAT": "csv"}, clear=True), patch(
            "ckite.run", return_value=body
        ), patch("ckite.wrap_classification_query_mapped", return_value=("wrapped", None)), patch(
            "ckite.render_with_ckidl", renderer
        ), patch("ckite.sys.stdout", stdout), patch("ckite.sys.stderr", stderr):
            assert ckite.main(["--output", output_path, "1+1"]) == 0
        assert stdout.buffer.getvalue() == b""
        with open(output_path, encoding="utf-8") as output:
            assert output.read() == "rendered\n"
        envelope = renderer.call_args.args[0]
        assert envelope["output_format"] == "csv"
        assert envelope["csv_separator"] == ","

        output_path = os.path.join(temp_dir, "keep.csv")
        with open(output_path, "w", encoding="utf-8") as output:
            output.write("keep")
        stdout = BinaryStdout()
        stderr = io.StringIO()
        renderer = Mock(side_effect=ckite.CKIPresentationError("unsupported_format", "not supported"))
        with patch.dict(os.environ, {"KX_MODE": "qsql", "KX_OUT_FORMAT": "csv"}, clear=True), patch(
            "ckite.run", return_value=body
        ), patch("ckite.wrap_classification_query_mapped", return_value=("wrapped", None)), patch(
            "ckite.render_with_ckidl", renderer
        ), patch("ckite.sys.stdout", stdout), patch("ckite.sys.stderr", stderr):
            assert ckite.main(["--output", output_path, "1+1"]) == 1
        with open(output_path, encoding="utf-8") as output:
            assert output.read() == "keep"
        assert stdout.buffer.getvalue() == b""
        error = json.loads(stderr.getvalue())
        assert error["stage"] == "presentation"
        assert error["success"] is False
        assert error["response"] is None
        assert error["error"] == {
            "kind": "presentation",
            "message": "PRESENTATION: not supported",
        }

        replace_path = os.path.join(temp_dir, "replace-fail.csv")
        with open(replace_path, "w", encoding="utf-8") as output:
            output.write("keep")
        stdout = BinaryStdout()
        stderr = io.StringIO()
        renderer = Mock(return_value="new\n")
        with patch.dict(os.environ, {"KX_MODE": "qsql", "KX_OUT_FORMAT": "csv"}, clear=True), patch(
            "ckite.run", return_value=body
        ), patch("ckite.wrap_classification_query_mapped", return_value=("wrapped", None)), patch(
            "ckite.render_with_ckidl", renderer
        ), patch("ckite.os.replace", side_effect=OSError("replace failed")), patch(
            "ckite.sys.stdout", stdout
        ), patch("ckite.sys.stderr", stderr):
            assert ckite.main(["--output", replace_path, "1+1"]) == 1
        with open(replace_path, encoding="utf-8") as output:
            assert output.read() == "keep"
        assert sorted(os.listdir(temp_dir)) == ["keep.csv", "out.csv", "replace-fail.csv"]
        assert stdout.buffer.getvalue() == b""
        assert json.loads(stderr.getvalue())["error"]["kind"] == "presentation"

        unsupported_path = os.path.join(temp_dir, "unsupported.csv")
        stdout = BinaryStdout()
        stderr = io.StringIO()
        unsupported_table = qsql_classified([{"col": "value"}], "simple_table", {"col": "q"})
        with patch.dict(os.environ, {"KX_MODE": "qsql", "KX_OUT_FORMAT": "csv"}, clear=True), patch(
            "ckite.run", return_value=unsupported_table
        ), patch("ckite.wrap_classification_query_mapped", return_value=("wrapped", None)), patch(
            "ckite.sys.stdout", stdout
        ), patch("ckite.sys.stderr", stderr):
            assert ckite.main(["--output", unsupported_path, "1+1"]) == 1
        assert not os.path.exists(unsupported_path)
        assert stdout.buffer.getvalue() == b""
        error = json.loads(stderr.getvalue())
        assert error["stage"] == "presentation"
        assert error["error"]["kind"] == "presentation"
        assert error["error"]["message"].startswith("PRESENTATION:")


def check_ckidl_library_contract():
    envelope = {
        "source": "qsql",
        "output_format": "pretty",
        "stage": "execution",
        "success": True,
        "response": {"value": 2, "alias_type": "atomic", "table_schema": -7},
        "source_extra_info": {},
        "error": None,
    }
    assert ckite.render_with_ckidl(envelope) == "2\n"

    envelope.update(
        output_format="json",
        response={
            "value": {"a": 1, "b": [2, 3]},
            "alias_type": "simple_dict",
            "table_schema": {"a": -7, "b": 7},
        },
    )
    assert json.loads(ckite.render_with_ckidl(envelope)) == envelope["response"]["value"]

    envelope["response"]["alias_type"] = "other"
    try:
        ckite.render_with_ckidl(envelope)
    except ckite.CKIPresentationError as exc:
        assert exc.code == "unsupported_alias"
        assert str(exc) == exc.message
    else:
        raise AssertionError("expected ckidl to reject alias_type=other")

    envelope.update(
        source="scratchpad",
        output_format="json",
        response={
            "value": {"nested": 1},
            "alias_type": "semi_simple_dict",
            "table_schema": 99,
        },
    )
    try:
        ckite.render_with_ckidl(envelope)
    except ckite.CKIPresentationError as exc:
        assert exc.code == "unsupported_alias"
    else:
        raise AssertionError("expected ckidl to reject semi_simple_dict from Scratchpad")


class TestCKITE(unittest.TestCase):
    def test_arguments_and_timeouts(self):
        check_arguments_and_timeouts()

    def test_dap_contract(self):
        check_dap_contract()

    def test_run_api_contract(self):
        check_run_api_contract()

    def test_available_daps_contract(self):
        check_available_daps_contract()

    def test_scratchpad_api_contract(self):
        check_scratchpad_api_contract()

    def test_request_timeout_handling(self):
        check_request_timeout_handling()

    def test_route_guards_fail_closed(self):
        check_route_guards_fail_closed()

    def test_cli_contract(self):
        check_cli_contract()

    def test_cli_raw_output_contract(self):
        check_cli_raw_output_contract()

    def test_cli_output_format_contract(self):
        check_cli_output_format_contract()

    def test_cli_file_mode_contract(self):
        check_cli_file_mode_contract()

    def test_cli_response_status_contract(self):
        check_cli_response_status_contract()

    def test_source_extra_info_contract(self):
        check_source_extra_info_contract()

    def test_cli_http_error_body_contract(self):
        check_cli_http_error_body_contract()

    def test_cli_discovery_error_body_contract(self):
        check_cli_discovery_error_body_contract()

    def test_cli_no_response_failure_contract(self):
        check_cli_no_response_failure_contract()

    def test_classification_wrapper_contract(self):
        check_classification_wrapper_contract()

    def test_backtrace_fetch_contract(self):
        check_backtrace_fetch_contract()

    def test_backtrace_caret_end_to_end_with_crlf_and_trailing_separator(self):
        check_backtrace_caret_end_to_end_with_crlf_and_trailing_separator()

    def test_backtrace_main_fixture_contract(self):
        check_backtrace_main_fixture_contract()

    def test_backtrace_failure_isolation_contract(self):
        check_backtrace_failure_isolation_contract()

    def test_classification_envelope_contract(self):
        check_classification_envelope_contract()

    def test_cli_presentation_and_destination_contract(self):
        check_cli_presentation_and_destination_contract()

    def test_ckidl_library_contract(self):
        check_ckidl_library_contract()


if __name__ == "__main__":
    unittest.main()
