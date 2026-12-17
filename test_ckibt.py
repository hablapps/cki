"""Pruebas offline del parser y renderer de backtraces."""

import json
from pathlib import Path
import unittest
from unittest.mock import patch

from ckibt import (
    QueryMap,
    build_backtrace,
    clean_frames,
    frames_from_dap_logs,
    frames_from_scratchpad,
    render_backtrace,
)
from ckite import wrap_classification_query


FIXTURE_DIR = Path(__file__).parent / "testdata" / "backtrace"
EXPECTED_CODES = {
    "scratchpad_nested_wrapped": ["{x+`a}", "{f x}", "f:{x+`a}; g:{f x}; g 1"],
    "scratchpad_raw": ["{x+`a}", "{x+`a} 1"],
    "qsql_lambda_wrapped": ["{x+`a}", "{x+`a} 1"],
    "qsql_lambda_raw": ["{x+`a}", "{x+`a} 1"],
    "qsql_multiline_wrapped": ["a:1;\nb:`x;\na+b"],
    "qsql_string_prefix_wrapped": ["{x+`a}", 'S:"a\\nb"; {x+`a} 1'],
    "qsql_multiline_raw": ["a:1;\nb:a+`x;\nb"],
    "qsql_multiline_lambda_raw": ["  y:x+1;\n  y+`a}", "{[x]\n  y:x+1;\n  y+`a}[1]"],
    # Con wrapper la lambda viaja en una línea; los marcos recuperan el texto original.
    "qsql_multiline_lambda_wrapped": ["{[x]\n  y:x+1;\n  y+`a}", "{[x]\n  y:x+1;\n  y+`a}[1]"],
}
EXPECTED_CARETS = {
    "scratchpad_nested_wrapped": [2, 1, 19],
    "scratchpad_raw": [2, 0],
    "qsql_lambda_wrapped": [2, 0],
    "qsql_lambda_raw": [2, 0],
    "qsql_multiline_wrapped": [12],
    "qsql_string_prefix_wrapped": [2, 10],
    "qsql_multiline_raw": [8],
    "qsql_multiline_lambda_raw": [12, 0],
    "qsql_multiline_lambda_wrapped": [17, 0],
}
EXPECTED_TEXT = {
    "scratchpad_nested_wrapped": (
        "  [2] f:{x+`a}\n"
        "          ^\n"
        "  [1] g:{f x}\n"
        "         ^\n"
        "  [0] f:{x+`a}; g:{f x}; g 1\n"
        "                         ^\n"
    ),
    "scratchpad_raw": (
        "  [1] {x+`a}\n"
        "        ^\n"
        "  [0] {x+`a} 1\n"
        "      ^\n"
    ),
    "qsql_lambda_wrapped": (
        "  [1] {x+`a}\n"
        "        ^\n"
        "  [0] {x+`a} 1\n"
        "      ^\n"
    ),
    "qsql_lambda_raw": (
        "  [1] {x+`a}\n"
        "        ^\n"
        "  [0] {x+`a} 1\n"
        "      ^\n"
    ),
    "qsql_multiline_wrapped": "  [0] a:1;\n      b:`x;\n      a+b\n       ^\n",
    "qsql_string_prefix_wrapped": (
        "  [1] {x+`a}\n"
        "        ^\n"
        '  [0] S:"a\\nb"; {x+`a} 1\n'
        "                ^\n"
    ),
    # Sin wrapper (--file): q solo muestra ±1 línea; el marco externo se completa con la query.
    "qsql_multiline_raw": "  [0] a:1;\n      b:a+`x;\n         ^\n      b\n",
    "qsql_multiline_lambda_raw": (
        "  [1]   y:x+1;\n"
        "        y+`a}\n"
        "         ^\n"
        "  [0] {[x]\n"
        "      ^\n"
        "        y:x+1;\n"
        "        y+`a}[1]\n"
    ),
    "qsql_multiline_lambda_wrapped": (
        "  [1] {[x]\n"
        "        y:x+1;\n"
        "        y+`a}\n"
        "         ^\n"
        "  [0] {[x]\n"
        "      ^\n"
        "        y:x+1;\n"
        "        y+`a}[1]\n"
    ),
}


def fixture_json(name):
    with (FIXTURE_DIR / name).open(encoding="utf-8") as source:
        return json.load(source)


def test_query_map(query, wrapped):
    """Construye segmentos para las pruebas sin depender del transporte."""
    split_at = query.rfind(";")
    if split_at >= 0:
        prefix, expression = query[:split_at].strip(), query[split_at + 1 :].strip()
    else:
        prefix, expression = "", query.strip()
    segments = []
    for part, original_start, last in (
        (prefix, query.find(prefix), False),
        (expression, query.rfind(expression), True),
    ):
        if not part:
            continue
        normalized = part.replace("\r", " ").replace("\n", " ")
        wrapped_start = wrapped.rfind(normalized) if last else wrapped.find(normalized)
        if wrapped_start < 0 or query[original_start : original_start + len(part)] != part:
            raise AssertionError(f"no se encontró el segmento {part!r} en el wrapper")
        segments.append((wrapped_start, original_start, len(part)))
    segments.sort()
    return QueryMap(wrapped, query, tuple(segments))


def read_case_frames(case):
    if case["mode"] == "scratchpad":
        filename = case.get("envelope") or case["response"]
        body = fixture_json(filename)
        stacktrace = body.get("source_extra_info", {}).get("stacktrace", body.get("stacktrace"))
        return frames_from_scratchpad(stacktrace)
    return frames_from_dap_logs(fixture_json(case["logs"]))


class CkiBacktraceTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.cases = fixture_json("cases.json")

    @patch("ckite.CLASSIFICATION_HELPERS", (FIXTURE_DIR / "helpers.q").read_text(encoding="utf-8").rstrip("\n"))
    def test_real_fixtures_clean_to_original_queries(self):
        for name, case in self.cases.items():
            if not isinstance(case, dict):
                continue
            with self.subTest(case=name):
                raw_frames = read_case_frames(case)
                self.assertIsNotNone(raw_frames)

                query_map = None
                if case["suffix"]:
                    wrapped = wrap_classification_query(case["query"], case["suffix"])
                    if case["mode"] == "scratchpad":
                        self.assertEqual(raw_frames[-1]["code"], wrapped)
                    else:
                        decorated = next(
                            frame["code"]
                            for frame in raw_frames
                            if frame["code"].startswith("{\n") and frame["code"].endswith("\n}")
                        )
                        self.assertEqual(decorated[2:-2], wrapped)
                    query_map = test_query_map(case["query"], wrapped)
                    for wrapped_start, original_start, length in query_map.segments:
                        expected = case["query"][original_start : original_start + length]
                        expected = expected.replace("\r", " ").replace("\n", " ")
                        self.assertEqual(wrapped[wrapped_start : wrapped_start + length], expected)
                elif case["mode"] == "qsql":
                    # Unwrapped QSQL backtraces come from --file, which uses an identity map.
                    query_map = QueryMap(case["query"], case["query"], ((0, 0, len(case["query"])),))

                clean = clean_frames(raw_frames, query_map)
                self.assertEqual([frame["code"] for frame in clean], EXPECTED_CODES[name])
                self.assertEqual([frame["caret"] for frame in clean], EXPECTED_CARETS[name])
                origin = "scratchpad_stacktrace" if case["mode"] == "scratchpad" else "observe_logs"
                backtrace = build_backtrace(raw_frames, query_map, origin)
                self.assertIsNotNone(backtrace)
                self.assertEqual(backtrace["text"], EXPECTED_TEXT[name])
                for frame in clean:
                    self.assertNotIn(".ckidl_", frame["code"])
                    self.assertNotIn(".ckidl_", frame["name"] or "")
                    self.assertNotIn("(.kxi.qsql)", frame["code"])
                    self.assertNotIn(".kxdstgt.", frame["code"])
                    self.assertNotIn("(.pe.", frame["code"])
                    self.assertNotIn("(.da.", frame["code"])

    def test_caret_in_wrapper_falls_back_to_user_expression(self):
        query = 'S:"a\\nb"; {x+`a} 1'
        wrapped = wrap_classification_query(query, "test-wrapper")
        query_map = test_query_map(query, wrapped)
        frames = [{"name": None, "code": wrapped, "caret": wrapped.index(".check_format[")}]

        clean = clean_frames(frames, query_map)

        self.assertEqual(len(clean), 1)
        self.assertEqual(clean[0]["code"], query)
        self.assertEqual(clean[0]["caret"], query.index("{x+`a} 1"))
        self.assertNotIn(".ckidl_", render_backtrace(clean))

    def test_helper_frames_are_removed_without_relying_on_position(self):
        helper = "{[v]   t:type v;   (t<0h) | ((t>=1h)&(t<=19h)) }"
        cleaned = clean_frames(
            [
                {"name": ".ckidl_abc.simple_value", "code": helper, "caret": 0},
                {"name": None, "code": helper, "caret": 0},
                {"name": "user", "code": "{x+`a}", "caret": 2},
            ],
            None,
        )
        self.assertEqual(cleaned, [{"name": "user", "code": "{x+`a}", "caret": 2}])

    def test_malformed_api_inputs_return_none(self):
        malformed_stacktraces = (
            None,
            {},
            [None],
            [{"name": "", "text": ["only one"]}],
            [{"name": "", "text": ["", "code"]}],
            [{"name": 3, "text": ["", "code"]}],
            [{"name": "", "text": [1, "code"]}],
            [{"name": "", "isNested": "false", "text": ["", "code"]}],
        )
        for stacktrace in malformed_stacktraces:
            with self.subTest(stacktrace=stacktrace):
                self.assertIsNone(frames_from_scratchpad(stacktrace))

        malformed_logs = (
            None,
            {},
            [None],
            [{"message": "ordinary log"}],
            [{"message": "[dap-hdb] Backtrace:\nnot a frame"}],
            [{"message": "[dap-hdb] Backtrace:\n  [1]"}],
            [{"message": "[dap-hdb] Backtrace:\n  [1] code\n ^"}],
        )
        for entries in malformed_logs:
            with self.subTest(entries=entries):
                self.assertIsNone(frames_from_dap_logs(entries))

    def test_render_keeps_internal_to_external_order_and_outer_numbering(self):
        frames = [
            {"name": "inner", "code": "inner", "caret": None},
            {"name": "middle", "code": "middle", "caret": None},
            {"name": "outer", "code": "outer", "caret": None},
        ]
        backtrace = build_backtrace(frames, None, "observe_logs")
        self.assertEqual([frame["name"] for frame in backtrace["frames"]], ["inner", "middle", "outer"])
        self.assertEqual(
            backtrace["text"],
            "  [2] inner:inner\n"
            "  [1] middle:middle\n"
            "  [0] outer:outer\n",
        )

    def test_build_backtrace_contract(self):
        frames = [{"name": None, "code": "query", "caret": 2}]
        expected_text = "  [0] query\n        ^\n"
        self.assertEqual(
            build_backtrace(frames, None, "scratchpad_stacktrace"),
            {
                "origin": "scratchpad_stacktrace",
                "frames": frames,
                "text": expected_text,
            },
        )
        self.assertIsNone(build_backtrace([], None, "observe_logs"))
        self.assertIsNone(build_backtrace(frames, None, "unknown"))


if __name__ == "__main__":
    unittest.main()
