#!/usr/bin/env python3
"""Offline checks for print capture; run with ``python3 test_ckipr.py``."""

import io
import json
import os
import re
import tempfile
import unittest
from unittest.mock import patch
from urllib.parse import parse_qs, urlsplit

import ckibt
import ckipr
import ckite
from ckite import CKIError
from test_ckite import encoded, token_with_username

MARKS = ckipr.Marks("CKIB_" + "a" * 32, "CKIE_" + "a" * 32)
CORR = "log-corr"


def line(message, **fields):
    return {"message": message, "level": "INFO", "time": "", **fields}


def kx_log(message, level="ERROR", corr=CORR):
    return line(message, level=level, corr=corr, time="2026-12-17T07:28:25.377z")


BEGIN, END = line(MARKS.begin), line(MARKS.end)


class ExtractTests(unittest.TestCase):
    def check(self, entries, lines, complete, log_corr=None):
        self.assertEqual(ckipr.extract_prints(entries, MARKS, log_corr), (lines, complete))

    def test_both_streams_between_marks(self):
        self.check(
            [line("otra"), BEGIN, line("`uno"), line("  a| 1 "), END, BEGIN, line("err"), END, line("otra")],
            ["`uno", "  a| 1 ", "err"], True,
        )

    def test_no_prints(self):
        self.check([BEGIN, BEGIN, END, END], [], True)

    def test_incomplete_until_both_end_marks(self):
        for entries in ([], None, {}, [BEGIN], [BEGIN, BEGIN, END]):
            self.check(entries, [], False)
        self.check([BEGIN, line("x")], ["x"], False)

    def test_text_sharing_a_line_with_the_marks(self):
        self.check(
            [line("q)q)" + MARKS.begin), line("sin salto" + MARKS.end), END], ["sin salto"], True
        )

    def test_kx_logs_are_not_prints(self):
        self.check([BEGIN, kx_log("Connected", "INFO"), line("x"), kx_log("ajeno", corr="otro"), END, END], ["x"], True, CORR)

    def test_failed_query_ends_at_its_error_log(self):
        backtrace = kx_log(f'Backtrace: -1"{MARKS.begin}"')
        self.check([BEGIN, BEGIN, line("antes"), kx_log("Error"), backtrace, line("ajeno")], ["antes"], True, CORR)
        self.check([kx_log("Error de sintaxis")], [], True, CORR)

    def test_other_runs_and_malformed_entries_are_ignored(self):
        other = line("CKIB_" + "b" * 32)
        self.check([other, line("ajeno"), BEGIN, None, {}, {"message": 1}, line("x"), END, END], ["x"], True)


class MarkTests(unittest.TestCase):
    def test_each_run_has_its_own_marks(self):
        self.assertNotEqual(ckipr.new_marks(), ckipr.new_marks())

    def test_strip_moves_the_caret(self):
        code = MARKS.print_begin + "1+`a; " + MARKS.print_end + "x"
        self.assertEqual(ckipr.strip_marks(code, code.index("+")), ("1+`a; x", 1))
        self.assertEqual(ckipr.strip_marks(code, len(code) - 1), ("1+`a; x", 6))
        self.assertEqual(ckipr.strip_marks(code, 5), ("1+`a; x", 0))
        self.assertEqual(ckipr.strip_marks(code), ("1+`a; x", None))

    def test_strip_keeps_user_text(self):
        for code in ('-1"hola"; -2"hola"; x', '-1"CKIB_corto"; x'):
            self.assertEqual(ckipr.strip_marks(code, 3), (code, 3))

    def test_new_marks_are_recognized(self):
        marks = ckipr.new_marks()
        self.assertEqual(ckipr.strip_marks_deep([{"text": [marks.print_begin, marks.print_end + "x", None, 1]}]),
                         [{"text": ["", "x", None, 1]}])

    def test_wrapped_query(self):
        marked, query_map = ckite.wrap_classification_query_mapped("a:1;\nshow a; a", "abc", MARKS)
        plain, _ = ckite.wrap_classification_query_mapped("a:1;\nshow a; a", "abc")
        self.assertEqual(ckipr.strip_marks(marked)[0], plain)
        self.assertTrue(marked.startswith(MARKS.print_begin))
        # `]-1"x"` would be a subtraction in q.
        self.assertIn(".ckidl_abc.check_format:{[v]   " + MARKS.print_end + "alias:", marked)
        self.assertEqual(query_map.to_original(marked.rindex("show a")), 5)

    def test_file_frames_show_only_the_file(self):
        for query in ("/ nota\nshow `x;\n1+`a;", "1+`a / nota", "1+`a"):
            wrapped, offset = ckipr.mark_file_query(query, MARKS)
            query_map = ckite.file_query_map(wrapped, query, offset)
            frame = {"name": None, "code": "{\n" + wrapped + "\n}", "caret": 2 + offset + query.index("+")}
            for used_map in (query_map, None):
                (clean,) = ckibt.clean_frames([frame], used_map)
                self.assertNotIn("CKI", clean["code"])
                self.assertEqual(clean["code"][clean["caret"]], "+")
            self.assertEqual(ckibt.clean_frames([frame], query_map)[0]["code"], query)


class FakeKX:
    """Answers ckite.request like KX: runs nothing, but logs what the sent query would print."""

    def __init__(self, result, prints=(), failed=False, logs_error=None, delay=0):
        self.result, self.prints, self.failed = result, list(prints), failed
        self.logs_error, self.delay = logs_error, delay
        self.logs, self.paths, self.queries = [], [], []

    def __call__(self, host, token, method, path, client_timeout, server_timeout, target, payload=None, *args, **kwargs):
        self.paths.append(path)
        if path.startswith("observe/"):
            if self.logs_error:
                raise self.logs_error
            self.delay -= 1
            return encoded([] if self.delay >= 0 else self.logs)
        if path == "kxicontroller/config" or path.endswith("config"):
            return encoded({"version": "1.19.8", "queryEnvironmentsEnabled": True})
        if path.endswith("meta") or "meta" in path.lower():
            return encoded({"payload": {"dap": [{"assembly": "asm", "instance": "hdb", "dap": "asm-dap-hdb-0:5081"}]}})
        query = payload.get("expression") or payload["query"]
        self.queries.append(query)
        begin, end = (re.search(f"CKI{kind}_[0-9a-f]{{32}}", query) for kind in "BE")
        if query.endswith("string .z.h"):
            self.logs += [line(end.group()), line(end.group())]
            return encoded({"error": False, "data": '"scratch-pod"\n'})
        if begin:
            self.logs += [line(begin.group())] * 2 + [line(text) for text in self.prints]
            if self.failed:
                self.logs.append(kx_log("Error"))
            else:
                self.logs += [line(end.group())] * 2
        if isinstance(self.result, Exception):
            raise self.result
        return encoded(self.result)


ENV = {"KX_HOST": "https://kx.example", "KX_TOKEN": token_with_username("user"), "KX_ASSEMBLY": "asm", "KX_INSTANCE": "hdb"}
OK = {
    "scratchpad": {"error": False, "data": "2\n`atomic\n-7h\n"},
    "qsql": {"header": {"rc": 0, "logCorr": CORR}, "payload": [2, "atomic", -7]},
}
FAILED = {
    "scratchpad": {"error": True, "errorMsg": "type", "data": None, "stacktrace": [
        {"name": "", "text": [MARKS.print_begin + "1", "+`a"]}]},
    "qsql": {"header": {"rc": 6, "ai": "type", "logCorr": CORR}, "payload": []},
}


class CliTests(unittest.TestCase):
    def run_cli(self, kx, argv=("1+1",), **env):
        stdout, stderr = io.StringIO(), io.StringIO()
        with patch.dict(os.environ, {**ENV, **env}, clear=True), patch("ckite.request", kx), patch(
            "ckite.discover_routes", return_value=("meta", "qsql")
        ), patch("ckite.resolve_dap", return_value=("asm", "asm-dap-hdb-0:5081")), patch(
            "ckite.get_host_version"), patch("ckite.time.sleep"), patch(
            "ckite.sys.stdout", stdout), patch("ckite.sys.stderr", stderr):
            code = ckite.main(list(argv))
        return code, stdout.getvalue(), stderr.getvalue()

    def test_prints_by_default(self):
        for mode, pod in (("scratchpad", "scratch-pod"), ("qsql", "asm-dap-hdb-0")):
            for value in (None, "", "1", "true", "no", " 0"):
                env = {"KX_MODE": mode, **({} if value is None else {"PRINTS": value})}
                kx = FakeKX(OK[mode], ["`hola", "  x"])
                self.assertEqual(self.run_cli(kx, **env), (0, "2\n", "`hola\n  x\n"), (mode, value))
                params = parse_qs(urlsplit(kx.paths[-1]).query)
                self.assertEqual((params["pod"], params["level"]), ([pod], ["INFO"]))

    def test_prints_0_restores_the_previous_behavior(self):
        for mode in OK:
            kx = FakeKX(OK[mode], ["`hola"])
            self.assertEqual(self.run_cli(kx, KX_MODE=mode, PRINTS="0"), (0, "2\n", ""))
            self.assertEqual(len(kx.queries), 1)
            self.assertNotIn("CKI", kx.queries[0])
            self.assertFalse(any("observe" in path for path in kx.paths))

    def test_raw_is_untouched(self):
        class Binary(io.StringIO):
            buffer = property(lambda self: self)

            def write(self, value):
                return super().write(value.decode() if isinstance(value, bytes) else value)

        for mode in OK:
            kx = FakeKX(OK[mode], ["`hola"])
            with patch("test_ckipr.io.StringIO", Binary):
                code, stdout, stderr = self.run_cli(kx, KX_MODE=mode, KX_RAW="1")
            self.assertEqual((code, json.loads(stdout), stderr), (0, OK[mode], ""))
            self.assertEqual(kx.queries, ["1+1"])

    def test_structured_output_stays_clean(self):
        for mode in OK:
            code, stdout, stderr = self.run_cli(FakeKX(OK[mode], ["`hola"]), KX_MODE=mode, KX_OUT_FORMAT="json")
            self.assertEqual((code, json.loads(stdout), stderr), (0, 2, "`hola\n"))

    def test_failed_query(self):
        for mode in FAILED:
            for as_http in (False, True):
                result = FAILED[mode]
                if as_http:
                    result = CKIError("HTTP 400", encoded(result), stage="execution", kind="http")
                code, stdout, stderr = self.run_cli(FakeKX(result, ["`antes"], failed=True), KX_MODE=mode, KX_OUT_FORMAT="json")
                self.assertEqual((code, stdout), (1, ""))
                first, envelope = stderr.splitlines()
                self.assertEqual(first, "`antes")
                self.assertFalse(json.loads(envelope)["success"])
                self.assertNotIn("CKI", stderr)

    def test_file(self):
        with tempfile.TemporaryDirectory() as directory:
            path = os.path.join(directory, "query.q")
            with open(path, "w", encoding="utf-8") as query_file:
                query_file.write("/ nota\nshow `x")
            kx = FakeKX(OK["qsql"], ["`x"])
            self.assertEqual(self.run_cli(kx, ["--file", path], KX_MODE="qsql"), (0, "Loaded\n", "`x\n"))
            self.assertIn("\n/ nota\nshow `x\n; ", kx.queries[0])
            kx = FakeKX(OK["qsql"], ["`x"])
            self.assertEqual(self.run_cli(kx, ["--file", path], KX_MODE="qsql", PRINTS="0"), (0, "Loaded\n", ""))
            self.assertEqual(kx.queries, ["/ nota\nshow `x"])

    def test_log_failures_never_affect_the_result(self):
        for mode in OK:
            for error in (CKIError("HTTP 403"), TimeoutError()):
                kx = FakeKX(OK[mode], ["`hola"], logs_error=error)
                self.assertEqual(self.run_cli(kx, KX_MODE=mode), (0, "2\n", ""))
                self.assertEqual(sum("observe" in path for path in kx.paths), 1)

    def test_waits_for_late_logs(self):
        for mode in OK:
            self.assertEqual(self.run_cli(FakeKX(OK[mode], ["`hola"], delay=2), KX_MODE=mode), (0, "2\n", "`hola\n"))

    def test_gives_up_when_the_marks_never_arrive(self):
        kx = FakeKX(OK["qsql"], delay=10**9)
        with patch("ckite.PRINTS_RETRY_WINDOW", 0.05):
            self.assertEqual(self.run_cli(kx, KX_MODE="qsql"), (0, "2\n", ""))

    def test_scratchpad_without_response_is_not_queried_again(self):
        error = CKIError("TIMEOUT", stage="execution", kind="timeout")
        kx = FakeKX(error)
        self.assertEqual(self.run_cli(kx)[0], 1)
        self.assertEqual(len(kx.queries), 1)


if __name__ == "__main__":
    unittest.main()
