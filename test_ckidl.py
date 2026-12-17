"""Offline source-parity checks; run with `python3 test_ckidl.py`."""

import csv
import io
import json

import yaml

from ckidl import RenderError, render, render_error


def envelope(source, output_format, alias_type, value, table_schema, **options):
    return {
        "source": source,
        "success": True,
        "error": None,
        "output_format": output_format,
        **options,
        "response": {"value": value, "alias_type": alias_type, "table_schema": table_schema},
    }


def expect_error(code, value):
    try:
        render(value)
    except RenderError as exc:
        assert exc.code == code, (exc.code, code)
        assert str(exc) == exc.message
    else:
        raise AssertionError(f"expected RenderError({code!r})")


def same_output(alias, schema, qsql_value, scratchpad_value, formats):
    for output_format in formats:
        qsql = render(envelope("qsql", output_format, alias, qsql_value, schema))
        scratchpad = render(envelope("scratchpad", output_format, alias, scratchpad_value, schema))
        assert qsql == scratchpad, (alias, output_format, qsql, scratchpad)


def check_simple_list_pretty():
    cases = (
        ("qsql", 1, [True, False], "true\nfalse\n"),
        ("scratchpad", 1, "010b", "false\ntrue\nfalse\n"),
        ("qsql", 2, ["12345678-1234-5678-1234-567812345678"], "12345678-1234-5678-1234-567812345678\n"),
        ("scratchpad", 2, "0x12345678123456781234567812345678", "12345678-1234-5678-1234-567812345678\n"),
        ("qsql", 5, [1, -2], "1\n-2\n"),
        ("qsql", 6, [3], "3\n"),
        ("qsql", 7, [0, 1], "0\n1\n"),
        ("qsql", 8, [1.25, 2, 1.2000000476837158], "1.25\n2.0\n1.2\n"),
        ("qsql", 9, ["2.5f"], "2.5\n"),
        ("qsql", 10, "line\nbreak", "line\\nbreak\n"),
        ("qsql", 11, ["alpha", "beta"], "alpha\nbeta\n"),
        ("qsql", 13, [0, 1, -1], "2000-01-01\n2000-02-01\n1999-12-01\n"),
        ("qsql", 13, ["2024-02"], "2024-02-01\n"),
        ("qsql", 14, [0, 1], "2000-01-01\n2000-01-02\n"),
        ("qsql", 14, ["2024.02.03"], "2024-02-03\n"),
        ("qsql", 12, [0, 1], "2000-01-01T00:00:00.000000000\n2000-01-01T00:00:00.000000001\n"),
        ("qsql", 12, ["2024-02-03T04:05:06.123456789"], "2024-02-03T04:05:06.123456789\n"),
        ("qsql", 15, [0.5, 1], "2000-01-01T12:00:00.000\n2000-01-02T00:00:00.000\n"),
        ("qsql", 15, ["2024.02.03T04:05:06.123"], "2024-02-03T04:05:06.123\n"),
        ("qsql", 16, [1, 90_061_000_000_007], "0D00:00:00.000000001\n1D01:01:01.000000007\n"),
        ("qsql", 17, [0, 1439], "00:00\n23:59\n"),
        ("qsql", 18, [1, 86399], "00:00:01\n23:59:59\n"),
        ("qsql", 19, [1, 86_399_999], "00:00:00.001\n23:59:59.999\n"),
        ("scratchpad", 1, "010b", "false\ntrue\nfalse\n"),
        ("scratchpad", 5, "1h 2h", "1\n2\n"),
        ("scratchpad", 6, "1i 2i", "1\n2\n"),
        ("scratchpad", 7, ",3", "3\n"),
        ("scratchpad", 8, "1.5e 2e", "1.5\n2.0\n"),
        ("scratchpad", 9, "2.5f", "2.5\n"),
        ("scratchpad", 10, '"ab"', "ab\n"),
        ("scratchpad", 11, "`alpha.beta`beta-2", "alpha.beta\nbeta-2\n"),
        ("scratchpad", 13, "2000.01m 2000.02m", "2000-01-01\n2000-02-01\n"),
        ("scratchpad", 14, "2000.01.01 2000.01.02", "2000-01-01\n2000-01-02\n"),
        ("scratchpad", 12, "2000.01.01D00:00:00.000000000 2000.01.01D00:00:00.000000001", "2000-01-01T00:00:00.000000000\n2000-01-01T00:00:00.000000001\n"),
        ("scratchpad", 15, "2000.01.01T00:00:00.000 2000.01.01T12:00:00.000", "2000-01-01T00:00:00.000\n2000-01-01T12:00:00.000\n"),
        ("scratchpad", 16, "0D00:00:00.000000001 1D01:01:01.000000007", "0D00:00:00.000000001\n1D01:01:01.000000007\n"),
        ("scratchpad", 17, "00:00 23:59", "00:00\n23:59\n"),
        ("scratchpad", 18, "00:00:00 23:59:59", "00:00:00\n23:59:59\n"),
        ("scratchpad", 19, "00:00:00.001 23:59:59.999", "00:00:00.001\n23:59:59.999\n"),
    )
    for source, q_type, value, expected in cases:
        assert render(envelope(source, "pretty", "simple_list", value, q_type)) == expected

    expect_error("unsupported_type", envelope("qsql", "pretty", "simple_list", [1], 4))
    expect_error("invalid_envelope", envelope("qsql", "pretty", "simple_list", [1], 3))
    expect_error("invalid_value", envelope("scratchpad", "pretty", "simple_list", "not q integers", 7))


def check_source_parity():
    same_output("atomic", -7, 42, "42", ("pretty", "json", "csv"))
    same_output("atomic", -11, "alpha", "`alpha", ("pretty", "json", "csv"))
    same_output("atomic", -10, "x", '"x"', ("pretty", "json", "csv"))
    same_output("atomic", -10, None, '" "', ("pretty", "json", "csv"))
    same_output("atomic", -2, None, "0Ng", ("pretty", "json", "csv"))
    same_output("atomic", -14, 0, "2000.01.01", ("pretty", "json", "csv"))

    same_output("simple_list", 1, [False, True], "01b", ("pretty", "json", "csv"))
    guid = "12345678-1234-5678-1234-567812345678"
    same_output("simple_list", 2, [guid], "0x12345678123456781234567812345678", ("pretty", "json", "csv"))
    same_output("simple_list", 4, [15, 16], "0x0f 0x10", ("json", "csv"))
    same_output("simple_list", 7, [1, 2], "1 2", ("pretty", "json", "yaml", "csv"))
    same_output("simple_list", 7, [], "0#0j", ("pretty", "json", "yaml", "csv"))
    same_output("simple_list", 10, "", '""', ("pretty", "json", "yaml", "csv"))
    same_output("simple_list", 8, [1.25, 2.0], "1.25e 2e", ("pretty", "json", "yaml", "csv"))
    same_output("simple_list", 10, "hello", '"hello"', ("pretty", "json", "yaml", "csv"))
    same_output("simple_list", 11, ["alpha", "beta"], "`alpha`beta", ("pretty", "json", "yaml", "csv"))
    same_output("simple_list", 11, [], "symbol$()", ("pretty", "json", "yaml", "csv"))
    same_output("simple_list", 14, [0, 1], "2000.01.01 2000.01.02", ("pretty", "json", "csv"))
    same_output("simple_list", 9, [None, float("inf"), float("-inf")], "0n 0w -0w", ("pretty", "json", "csv"))

    dict_schema = {"a": -7, "b": 7, "c": -10}
    qsql_dict = {"a": 1, "b": [2, 3], "c": "x"}
    scratchpad_dict = '`a`b`c!(1;2 3;"x")'
    same_output("simple_dict", dict_schema, qsql_dict, scratchpad_dict, ("pretty", "json", "yaml", "csv"))
    assert render(envelope("qsql", "pretty", "simple_dict", qsql_dict, dict_schema)) == "a: 1\nb: 2, 3\nc: x\n"

    table_schema = {"col_1": "j", "col_2": "C"}
    qsql_table = [{"col_1": 0, "col_2": "row 1"}, {"col_1": 1, "col_2": "row 2"}]
    scratchpad_table = '+`col_1`col_2!(0 1;("row 1";"row 2"))'
    same_output("simple_table", table_schema, qsql_table, scratchpad_table, ("pretty", "json", "csv"))
    assert render(envelope("qsql", "pretty", "simple_table", qsql_table, table_schema)) == (
        "col_1 | col_2\n------|------\n0     | row 1\n1     | row 2\n"
    )

    temporal_schema = {"date": "d", "stamp": "p", "ratio": "e"}
    qsql_temporal_table = [{"date": 0, "stamp": 0, "ratio": 1.5}]
    scratchpad_temporal_table = (
        '+`date`stamp`ratio!(,2000.01.01;,2000.01.01D00:00:00.000000000;,1.5e)'
    )
    same_output(
        "simple_table", temporal_schema, qsql_temporal_table, scratchpad_temporal_table, ("pretty", "json", "csv")
    )

    typed_schema = {"flag": "b", "id": "g"}
    typed_qsql = [{"flag": True, "id": guid}]
    typed_scratchpad = "+`flag`id!(,1b;,0x12345678123456781234567812345678)"
    same_output("simple_table", typed_schema, typed_qsql, typed_scratchpad, ("pretty", "json", "csv"))

    special_schema = {"n": "j", "ratio": "f", "day": "d"}
    special_qsql = [{"n": None, "ratio": float("inf"), "day": -(1 << 31)}]
    special_scratchpad = "+`n`ratio`day!(,0N;,0w;,0Nd)"
    same_output("simple_table", special_schema, special_qsql, special_scratchpad, ("pretty", "json", "csv"))


def check_empty_tables():
    """Cada texto Scratchpad es el que devuelve KX para una tabla sin filas."""
    cases = (
        ({"a": "j", "b": "s"}, "+`a`b!(`long$();`symbol$())", "a | b\n--|--\n", "a,b\r\n"),
        ({"a": "j"}, "+(,`a)!,`long$()", "a\n-\n", "a\r\n"),
        ({"s": " "}, "+(,`s)!,()", "s\n-\n", "s\r\n"),
        ({"a": " ", "c": "c"}, '+`a`c!(();"")', "a | c\n--|--\n", "a,c\r\n"),
        ({"a": "p", "b": "g"}, "+`a`b!(`s#`timestamp$();`guid$())", "a | b\n--|--\n", "a,b\r\n"),
    )
    for schema, text, pretty, csv_text in cases:
        same_output("simple_table", schema, [], text, ("pretty", "json", "csv"))
        assert render(envelope("scratchpad", "pretty", "simple_table", text, schema)) == pretty
        assert render(envelope("scratchpad", "json", "simple_table", text, schema)) == "[]\n"
        assert render(envelope("scratchpad", "csv", "simple_table", text, schema)) == csv_text
    expect_error("unsupported_type", envelope("qsql", "json", "simple_table", [{"a": 1}], {"a": " "}))

    # Una sola columna con filas: q enlista la clave y el valor.
    formats = ("pretty", "json", "csv")
    same_output("simple_table", {"a": "j"}, [{"a": 1}, {"a": 2}], "+(,`a)!,1 2", formats)
    same_output("simple_table", {"a": "j"}, [{"a": 1}], "+(,`a)!,,1", formats)
    same_output("simple_table", {"s": "C"}, [{"s": "ab"}], '+(,`s)!,,"ab"', formats)
    same_output("simple_table", {"s": "C"}, [{"s": "ab"}, {"s": "cd"}], '+(,`s)!,("ab";"cd")', formats)


def check_functions():
    source = '{[a]\n  b:a; / ñandú\t"q" \\\n  b}'
    text = r'''"{[a]\n  b:a; / \303\261and\303\272\t\"q\" \\\n  b}"'''
    same_output("function", 100, source, text, ("pretty", "json", "csv"))
    assert render(envelope("scratchpad", "pretty", "function", text, 100)) == source + "\n"
    assert json.loads(render(envelope("scratchpad", "json", "function", text, 100))) == source
    csv_text = render(envelope("scratchpad", "csv", "function", text, 100))
    assert list(csv.reader(io.StringIO(csv_text, newline=""))) == [["value"], [source]]
    same_output("function", 102, "+", ',"+"', ("pretty", "json", "csv"))

    expect_error("unsupported_format", envelope("qsql", "yaml", "function", "{x}", 100))
    expect_error("invalid_envelope", envelope("qsql", "json", "function", "{x}", 99))
    expect_error("invalid_value", envelope("qsql", "json", "function", None, 100))
    expect_error("invalid_value", envelope("scratchpad", "json", "function", '"{x', 100))


def check_serialization_and_errors():
    assert json.loads(render(envelope("qsql", "json", "atomic", 42, -7))) == 42
    assert render(envelope("qsql", "pretty", "atomic", 15, -4)) == "byte:15\n"
    assert json.loads(render(envelope("scratchpad", "json", "simple_dict", '`a`b!(1;2 3)', {"a": -7, "b": 7}))) == {
        "a": 1,
        "b": [2, 3],
    }
    assert yaml.safe_load(render(envelope("scratchpad", "yaml", "simple_list", "1 2", 7))) == [1, 2]

    special_values = render(envelope("scratchpad", "json", "simple_list", "0N -0W 0W", 7))
    assert json.loads(special_values) == [None, "-Infinity", "+Infinity"]

    table = envelope(
        "qsql",
        "csv",
        "simple_table",
        [
            {"name": "row;one", "count": "1", "ratio": "1.25"},
            {"count": 2, "name": "row two", "ratio": 2.5},
        ],
        {"count": "j", "ratio": "f", "name": "C"},
        csv_separator=";",
    )
    assert list(csv.reader(io.StringIO(render(table), newline=""), delimiter=";")) == [
        ["count", "ratio", "name"],
        ["1", "1.25", "row;one"],
        ["2", "2.5", "row two"],
    ]

    dict_csv = render(envelope("qsql", "csv", "simple_dict", {"a": 1, "b": [2, 3]}, {"a": -7, "b": 7}))
    assert list(csv.reader(io.StringIO(dict_csv, newline=""))) == [
        ["key", "value"], ["a", "1"], ["b", "[2,3]"]
    ]
    list_csv = render(envelope("scratchpad", "csv", "simple_list", "1 2", 7))
    assert list(csv.reader(io.StringIO(list_csv, newline=""))) == [["value"], ["1"], ["2"]]

    quoted_table = envelope(
        "scratchpad",
        "csv",
        "simple_table",
        '+`col_1`col_2!(0 1;("row; one";"line\\ninside"))',
        {"col_1": "j", "col_2": "C"},
        csv_separator=";",
    )
    assert list(csv.reader(io.StringIO(render(quoted_table), newline=""), delimiter=";")) == [
        ["col_1", "col_2"], ["0", "row; one"], ["1", "line\ninside"]
    ]

    empty_table = envelope("scratchpad", "csv", "simple_table", "+`value!0#0j", {"value": "j"})
    assert list(csv.reader(io.StringIO(render(empty_table), newline=""))) == [["value"]]
    empty_dict = envelope("scratchpad", "json", "simple_dict", "()!()", {})
    assert json.loads(render(empty_dict)) == {}

    expect_error("unsupported_alias", envelope("qsql", "pretty", "other", 1, -7))
    expect_error("unsupported_alias", envelope("scratchpad", "json", "semi_simple_dict", {}, 99))
    expect_error("unsupported_type", envelope("qsql", "pretty", "simple_list", [1], 4))
    expect_error("invalid_envelope", envelope("qsql", "pretty", "atomic", 1, 7))
    expect_error("invalid_envelope", envelope("qsql", "json", "simple_dict", {"a": 1}, 99))
    expect_error("invalid_envelope", envelope("qsql", "json", "simple_dict", {"a": 1}, {"a": True}))
    expect_error("invalid_value", envelope("scratchpad", "json", "simple_dict", '`a`b!1 2', {"a": -7}))
    expect_error("invalid_value", envelope("scratchpad", "json", "simple_table", "not a q table", {"value": "j"}))
    expect_error("invalid_csv_separator", envelope("qsql", "csv", "simple_table", [], {}, csv_separator="\n"))
    expect_error("unsupported_format", envelope("qsql", "yaml", "simple_table", [], {}))


def check_error_rendering():
    error = {"success": False, "error": {"kind": "api", "message": "API: query failed"}}
    assert render_error(error) == "API: query failed\n"

    error["error"]["backtrace"] = {
        "origin": "scratchpad_stacktrace",
        "frames": [{"name": None, "code": "{x+`a} 1", "caret": 2}],
        "text": "  [0] {x+`a} 1\n        ^\n",
    }
    assert render_error(error) == "API: query failed\nBacktrace:\n  [0] {x+`a} 1\n        ^\n"

    invalid_envelopes = (
        None,
        {},
        {"success": True, "error": error["error"]},
        {"success": False, "error": None},
        {"success": False, "error": {"message": 1}},
        {"success": False, "error": {"message": ""}},
    )
    for invalid in invalid_envelopes:
        try:
            render_error(invalid)
        except RenderError as exc:
            assert exc.code == "invalid_envelope"
        else:
            raise AssertionError(f"expected invalid error envelope: {invalid!r}")


def demo():
    check_simple_list_pretty()
    check_source_parity()
    check_empty_tables()
    check_functions()
    check_serialization_and_errors()
    check_error_rendering()


if __name__ == "__main__":
    demo()
