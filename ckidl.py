"""Pure renderers for ckite's source-aware response envelope."""

from collections.abc import Mapping
from datetime import date, datetime, timedelta
import csv
import io
import json
import math
import re
import uuid
from pprint import pformat
from typing import Any


_FORMATS = {
    "atomic": {"pretty", "json", "csv"},
    "simple_list": {"pretty", "json", "yaml", "csv"},
    "simple_dict": {"pretty", "json", "yaml", "csv"},
    "simple_table": {"pretty", "json", "csv"},
    "semi_simple_dict": {"json", "yaml"},
    "function": {"pretty", "json", "csv"},
}
_Q_TABLE_CODES = {
    "b": 1, "g": 2, "x": 4, "h": 5, "i": 6, "j": 7, "e": 8, "f": 9,
    "m": 13, "d": 14, "p": 12, "z": 15, "n": 16, "u": 17, "v": 18,
    "t": 19, "c": 10, "s": 11, "C": 10,
}
# " " es el tipo de una columna `()`: solo se admite en tablas sin filas.
_TABLE_TYPES = set(_Q_TABLE_CODES) | {" "}
_Q_EMPTY_COLUMN_RE = re.compile(r"(?:`[supg]#)?(?:\(\)|`[a-z]+\$\(\)|0#.*)")
_Q_VALUE_TYPES = set(_Q_TABLE_CODES.values())
_Q_EPOCH = datetime(2000, 1, 1)
_Q_SENTINELS = {
    5: {"0Nh": None, "0Wh": "+Infinity", "-0Wh": "-Infinity"},
    6: {"0Ni": None, "0Wi": "+Infinity", "-0Wi": "-Infinity"},
    7: {"0N": None, "0Nj": None, "0W": "+Infinity", "0Wj": "+Infinity", "-0W": "-Infinity", "-0Wj": "-Infinity"},
    8: {"0Ne": None, "0We": "+Infinity", "-0We": "-Infinity"},
    9: {"0n": None, "0w": "+Infinity", "-0w": "-Infinity"},
    12: {"0Np": None, "0Wp": "+Infinity", "-0Wp": "-Infinity"},
    13: {"0Nm": None, "0Wm": "+Infinity", "-0Wm": "-Infinity"},
    14: {"0Nd": None, "0Wd": "+Infinity", "-0Wd": "-Infinity"},
    15: {"0Nz": None, "0wz": "+Infinity", "-0wz": "-Infinity"},
    16: {"0Nn": None, "0Wn": "+Infinity", "-0Wn": "-Infinity"},
    17: {"0Nu": None, "0Wu": "+Infinity", "-0Wu": "-Infinity"},
    18: {"0Nv": None, "0Wv": "+Infinity", "-0Wv": "-Infinity"},
    19: {"0Nt": None, "0Wt": "+Infinity", "-0Wt": "-Infinity"},
}
_Q_SENTINEL_BITS = {5: 16, 6: 32, 7: 64, 12: 64, 13: 32, 14: 32, 16: 64, 17: 32, 18: 32, 19: 32}


class RenderError(ValueError):
    """A typed error that ckite can translate to its CLI error envelope."""

    def __init__(self, code: str, message: str) -> None:
        self.code = code
        self.message = message
        super().__init__(message)


def render(envelope: Mapping[str, Any]) -> str:
    """Normalize a successful source envelope, then render it without I/O."""
    if not isinstance(envelope, Mapping) or envelope.get("success") is not True or envelope.get("error") is not None:
        raise RenderError("invalid_envelope", "ckidl requiere un envelope exitoso sin error")
    source = envelope.get("source")
    if not isinstance(source, str) or source not in ("qsql", "scratchpad"):
        raise RenderError("invalid_envelope", "source debe ser qsql o scratchpad")

    response = envelope.get("response")
    if not isinstance(response, Mapping) or not {"value", "alias_type", "table_schema"} <= response.keys():
        raise RenderError("invalid_envelope", "response debe incluir value, alias_type y table_schema")
    alias_type = response["alias_type"]
    if not isinstance(alias_type, str):
        raise RenderError("invalid_envelope", "alias_type debe ser texto")
    if alias_type == "other":
        raise RenderError("unsupported_alias", "alias_type 'other' no tiene una representación soportada")
    if alias_type not in _FORMATS:
        raise RenderError("unsupported_alias", f"alias_type no soportado: {alias_type!r}")
    if alias_type == "semi_simple_dict" and source != "qsql":
        raise RenderError("unsupported_alias", "semi_simple_dict solo está soportado en qsql")

    output_format = envelope.get("output_format", "pretty")
    if not isinstance(output_format, str):
        raise RenderError("unsupported_format", "output_format debe ser texto")
    output_format = output_format.strip().lower()
    if output_format not in {"pretty", "csv", "json", "yaml"}:
        raise RenderError("unsupported_format", f"formato no soportado: {output_format!r}")
    if output_format not in _FORMATS[alias_type]:
        raise RenderError(
            "unsupported_format",
            f"formato {output_format!r} no compatible con alias_type {alias_type!r}",
        )

    value, columns = _normalize_response(
        response["value"], alias_type, response["table_schema"], source
    )
    if output_format == "pretty":
        return _pretty_value(value, alias_type, response["table_schema"], columns)
    if output_format == "csv":
        return _csv_value(value, alias_type, columns, envelope.get("csv_separator", ","))
    if output_format == "json":
        try:
            return json.dumps(value, ensure_ascii=False, indent=2, allow_nan=False) + "\n"
        except (TypeError, ValueError, RecursionError) as exc:
            raise RenderError("invalid_value", "response.value no se puede serializar como JSON") from exc
    return _yaml(value)


def render_error(envelope: Mapping[str, Any]) -> str:
    """Render a failed envelope as a message and, when available, its backtrace."""
    if not isinstance(envelope, Mapping) or envelope.get("success") is not False:
        raise RenderError("invalid_envelope", "ckidl requiere un envelope fallido")
    error = envelope.get("error")
    if (
        not isinstance(error, Mapping)
        or not isinstance(error.get("message"), str)
        or not error["message"]
    ):
        raise RenderError("invalid_envelope", "error debe incluir un mensaje de texto no vacío")

    lines = [error["message"].rstrip("\n")]
    backtrace = error.get("backtrace")
    if isinstance(backtrace, Mapping):
        trace = backtrace.get("text")
        if isinstance(trace, str) and trace.strip():
            lines.extend(("Backtrace:", trace.rstrip("\n")))
    return "\n".join(lines) + "\n"


def _normalize_response(value, alias_type, schema, source):
    if alias_type == "simple_table":
        columns = _table_columns(schema)
        if source == "scratchpad":
            value = _scratchpad_table_rows(value, columns)
        return _table_rows(value, columns), columns
    if alias_type == "simple_dict":
        if not isinstance(schema, Mapping) or not all(
            isinstance(name, str) and _valid_q_type(q_type, signed=True)
            for name, q_type in schema.items()
        ):
            raise RenderError("invalid_envelope", "table_schema de simple_dict debe mapear entradas a códigos q")
        return _normalize_simple_dict(value, schema, source), None
    if alias_type == "atomic":
        if not _valid_q_type(schema, signed=True) or schema >= 0:
            raise RenderError("invalid_envelope", "atomic requiere un código q negativo")
        return _normalize_q_scalar(value, -schema), None
    if alias_type == "simple_list":
        if not _valid_q_type(schema) or schema <= 0:
            raise RenderError("invalid_envelope", "simple_list requiere un código q positivo")
        return _normalize_simple_list(value, schema, source), None
    if alias_type == "function":
        return _function_text(value, schema, source), None
    if isinstance(schema, bool) or not isinstance(schema, int) or schema != 99:
        raise RenderError("invalid_envelope", "semi_simple_dict requiere el código q 99")
    if not isinstance(value, Mapping):
        raise RenderError("invalid_value", "semi_simple_dict de QSQL debe ser un mapping")
    return value, None


def _function_text(value, schema, source):
    if isinstance(schema, bool) or not isinstance(schema, int) or schema < 100:
        raise RenderError("invalid_envelope", "function requiere un código q de 100 o superior")
    if not isinstance(value, str):
        raise RenderError("invalid_value", "la definición de function debe ser texto")
    return _q_source_string(value) if source == "scratchpad" else value


def _q_source_string(text):
    """Decodifica un literal string q, incluidos los bytes no ASCII que q escribe en octal."""
    match = re.fullmatch(r',?"((?:[^"\\]|\\.)*)"', text.strip(), re.DOTALL)
    if not match:
        raise RenderError("invalid_value", "literal string q de Scratchpad inválida")
    escapes = {b"n": b"\n", b"r": b"\r", b"t": b"\t"}

    def unescape(found):
        token = found.group(1)
        return bytes([int(token, 8)]) if len(token) == 3 else escapes.get(token, token)

    data = re.sub(rb"\\([0-3][0-7]{2}|.)", unescape, match.group(1).encode("utf-8"), flags=re.DOTALL)
    return data.decode("utf-8", "replace")


def _valid_q_type(value, signed=False):
    return (
        isinstance(value, int)
        and not isinstance(value, bool)
        and (abs(value) in _Q_VALUE_TYPES if signed else value in _Q_VALUE_TYPES)
    )


def _normalize_simple_list(value, q_type, source):
    values = _scratchpad_simple_list(value, q_type) if source == "scratchpad" else _qsql_simple_list(value, q_type)
    if q_type == 10:
        return values
    return [_normalize_q_scalar(item, q_type) for item in values]


def _normalize_simple_dict(value, schema, source):
    if source == "scratchpad":
        value = _scratchpad_simple_dict(value, schema)
    if not isinstance(value, Mapping) or set(value) != set(schema):
        raise RenderError("invalid_value", "simple_dict no coincide con las entradas de table_schema")
    normalized = {}
    for key, q_type in schema.items():
        item = value[key]
        if q_type < 0:
            normalized[key] = _normalize_q_scalar(item, -q_type)
        else:
            normalized[key] = _normalize_simple_list(item, q_type, source)
    return normalized


def _pretty_value(value, alias_type, schema, columns):
    if alias_type == "atomic":
        return _pretty_typed_scalar(value, -schema) + "\n"
    if alias_type == "function":
        return value + "\n"
    if alias_type == "simple_list":
        if schema == 4:
            raise RenderError("unsupported_type", "byte no está soportado en simple_list/pretty")
        if schema == 10:
            return ('""' if value == "" else _pretty_scalar(value)) + "\n"
        if not value:
            return "[]\n"
        return "".join(f"{_pretty_typed_scalar(item, schema)}\n" for item in value)
    if alias_type == "simple_dict":
        if not value:
            return "{}\n"
        lines = []
        for key, item in value.items():
            q_type = abs(schema[key])
            if q_type == 4 and schema[key] > 0:
                raise RenderError("unsupported_type", "byte no está soportado en simple_dict/pretty")
            if isinstance(item, list):
                rendered = ", ".join(_pretty_typed_scalar(element, q_type) for element in item) if item else "[]"
            elif q_type == 10 and item == "":
                rendered = '""'
            else:
                rendered = _pretty_typed_scalar(item, q_type)
            lines.append(f"{_pretty_key(key)}: {rendered}")
        return "\n".join(lines) + "\n"
    if alias_type == "simple_table":
        return _pretty_table(value, columns)
    return pformat(value, width=100, sort_dicts=False) + "\n"


def _pretty_typed_scalar(value, q_type):
    if value is None or isinstance(value, (str, bool)):
        return _pretty_scalar(value)
    if q_type == 4:
        return f"byte:{value}"
    if q_type == 8 and isinstance(value, float):
        text = format(value, ".7g")
        return text + ".0" if "." not in text and "e" not in text.lower() else text
    return _pretty_scalar(value)


def _pretty_scalar(value):
    if value is None:
        return "null"
    if isinstance(value, bool):
        return "true" if value else "false"
    if isinstance(value, str):
        return _pretty_string(value)
    return str(value)


def _pretty_key(value):
    return _pretty_string(value) if isinstance(value, str) else str(value)


def _pretty_table(rows, columns):
    names = [name for name, _ in columns]
    if not names:
        return ""
    cells = [[_pretty_typed_scalar(row[name], _Q_TABLE_CODES[q_type]) for name, q_type in columns] for row in rows]
    widths = [max([len(name), *(len(row[index]) for row in cells)]) for index, name in enumerate(names)]
    header = " | ".join(name.ljust(widths[index]) for index, name in enumerate(names))
    divider = "-|-".join("-" * width for width in widths)
    body = [" | ".join(row[index].ljust(widths[index]) for index in range(len(names))) for row in cells]
    return "\n".join([header, divider, *body]) + "\n"


def _csv_value(value, alias_type, columns, separator):
    if alias_type == "simple_table":
        return _csv(value, columns, separator)
    if alias_type in ("atomic", "function"):
        rows = [["value"], [_csv_scalar(value)]]
    elif alias_type == "simple_list":
        values = [value] if isinstance(value, str) else value
        rows = [["value"], *[[_csv_scalar(item)] for item in values]]
    elif alias_type == "simple_dict":
        rows = [["key", "value"]]
        for key, item in value.items():
            cell = json.dumps(item, ensure_ascii=False, separators=(",", ":"), allow_nan=False) if isinstance(item, list) else _csv_scalar(item)
            rows.append([key, cell])
    else:
        raise RenderError("unsupported_format", f"csv no es compatible con {alias_type!r}")
    return _write_csv(rows, separator)


def _csv_scalar(value):
    if value is None:
        return ""
    if isinstance(value, bool):
        return "true" if value else "false"
    if isinstance(value, (str, int, float)):
        return value
    raise RenderError("invalid_value", "valor no escalar para CSV")


def _write_csv(rows, separator):
    if not isinstance(separator, str) or len(separator) != 1 or separator in '\r\n"':
        raise RenderError("invalid_csv_separator", "csv_separator debe ser un carácter distinto de CR, LF y comillas")
    output = io.StringIO(newline="")
    csv.writer(output, delimiter=separator).writerows(rows)
    return output.getvalue()


def _q_special(value, q_type):
    if value is None:
        return True, None
    if isinstance(value, str):
        token = value.strip()
        if token in _Q_SENTINELS.get(q_type, {}):
            return True, _Q_SENTINELS[q_type][token]
        if q_type == 2 and token.lower() in {
            "0ng",
            "0x00000000000000000000000000000000",
            "00000000-0000-0000-0000-000000000000",
        }:
            return True, None
        if q_type == 11 and token in {"", "`"}:
            return True, None
    if q_type in _Q_SENTINEL_BITS and isinstance(value, int) and not isinstance(value, bool):
        bits = _Q_SENTINEL_BITS[q_type]
        minimum = -(1 << (bits - 1))
        maximum = (1 << (bits - 1)) - 1
        if value == minimum:
            return True, None
        if value == minimum + 1:
            return True, "-Infinity"
        if value == maximum:
            return True, "+Infinity"
    if q_type in {8, 9, 15} and isinstance(value, (int, float)) and not isinstance(value, bool):
        if math.isnan(value):
            return True, None
        if math.isinf(value):
            return True, "+Infinity" if value > 0 else "-Infinity"
    return False, None


def _normalize_q_scalar(value, q_type):
    if q_type not in _Q_VALUE_TYPES:
        raise RenderError("unsupported_type", f"tipo q no soportado: {q_type!r}")
    special, normalized = _q_special(value, q_type)
    if special:
        return normalized
    if q_type == 1:
        if isinstance(value, bool):
            return value
        if isinstance(value, str) and value.strip() in {"0b", "1b"}:
            return value.strip() == "1b"
        if isinstance(value, int) and value in (0, 1):
            return bool(value)
        raise RenderError("invalid_value", "valor q no coincide con boolean")
    if q_type == 2:
        return _q_guid(value)
    if q_type == 4:
        return _q_byte(value)
    if q_type in {5, 6, 7}:
        return _q_integer(value, q_type)
    if q_type in {8, 9}:
        return _q_float(value, q_type)
    if q_type == 10:
        if isinstance(value, str) and value.lstrip().startswith('"'):
            value = _q_string(value)
        if value == " ":
            return None
        if not isinstance(value, str) or len(value) != 1:
            raise RenderError("invalid_value", "valor q char debe ser un string de un carácter")
        return value
    if q_type == 11:
        if not isinstance(value, str):
            raise RenderError("invalid_value", "valor q symbol debe ser texto")
        token = value.strip()
        if token.startswith("`"):
            symbols = _q_symbol_list_items(token)
            if len(symbols) != 1:
                raise RenderError("invalid_value", "se esperaba un único símbolo q")
            return symbols[0]
        return token
    if q_type == 12:
        return _q_timestamp(value)
    if q_type == 13:
        return _q_month(value)
    if q_type == 14:
        return _q_date(value)
    if q_type == 15:
        return _q_datetime(value)
    if q_type == 16:
        return _q_timespan(value)
    return _q_time_of_day(value, q_type)


def _q_byte(value):
    if isinstance(value, bool):
        raise RenderError("invalid_value", "bool no coincide con byte q")
    if isinstance(value, str):
        token = value.strip()
        if re.fullmatch(r"0x[0-9a-fA-F]{2}", token):
            value = int(token[2:], 16)
        elif re.fullmatch(r"\d+", token):
            value = int(token)
    if not isinstance(value, int) or not 0 <= value <= 255:
        raise RenderError("invalid_value", "valor fuera del rango byte q")
    return value


def _q_guid(value):
    if not isinstance(value, str):
        raise RenderError("invalid_value", "valor q guid debe ser texto")
    token = value.strip()
    if token.startswith("0x") and re.fullmatch(r"0x[0-9a-fA-F]{32}", token):
        token = token[2:]
    try:
        return str(uuid.UUID(token))
    except (ValueError, AttributeError) as exc:
        raise RenderError("invalid_value", "literal q guid inválido") from exc


def _scratchpad_simple_dict(value, schema):
    if not isinstance(value, str):
        raise RenderError("invalid_value", "response.value de Scratchpad simple_dict debe ser texto q")
    parts = _split_q_top_level(value.strip(), "!")
    if len(parts) != 2:
        raise RenderError("invalid_value", "simple_dict Scratchpad debe tener la forma q claves!valores")
    keys = _scratchpad_dict_keys(parts[0])
    expected = list(schema)
    if keys != expected:
        raise RenderError("invalid_value", "claves q de simple_dict no coinciden con table_schema")
    values = _scratchpad_dict_values(parts[1], [schema[key] for key in keys])
    return dict(zip(keys, values))


def _scratchpad_dict_keys(text):
    text = text.strip()
    if text == "()":
        return []
    enlisted = text.startswith(",")
    if enlisted:
        text = text[1:].strip()
    if text.startswith("`"):
        return _q_symbol_list_items(text)
    if text.startswith('"'):
        chars = _q_string(text)
        return [chars] if enlisted else list(chars)
    match = re.fullmatch(r"([01]*)b", text)
    if match:
        bits = [bit == "1" for bit in match.group(1)]
        return ["1b" if bit else "0b" for bit in bits]
    wrapped = _q_unwrap(text)
    if wrapped is not None:
        if not wrapped.strip():
            return []
        items = _split_q_top_level(wrapped, ";")
        if len(items) > 1:
            return [_scratchpad_key(item) for item in items]
        return _scratchpad_dict_keys(wrapped)
    return [_scratchpad_key(item) for item in text.split()]


def _scratchpad_key(text):
    text = text.strip()
    if text.startswith(","):
        text = text[1:].strip()
    if text.startswith("`"):
        names = _q_symbol_list_items(text)
        if len(names) != 1:
            raise RenderError("invalid_value", "clave symbol de simple_dict inválida")
        return names[0]
    if text.startswith('"'):
        return _q_string(text)
    if text in {"0b", "1b"}:
        return text
    if re.fullmatch(r"0x[0-9a-fA-F]{2}", text):
        return text.lower()
    token = text
    if token[-1:] in {"h", "i", "j"} and token[:-1].lstrip("+-").isdigit():
        token = token[:-1]
    if re.fullmatch(r"[+-]?\d+", token):
        return str(int(token))
    if re.fullmatch(r"[+-]?(?:\d+(?:\.\d*)?|\.\d+)(?:[eE][+-]?\d+)?", token):
        return str(float(token))
    if token.startswith("0x") and re.fullmatch(r"0x[0-9a-fA-F]{32}", token):
        return _q_guid(token)
    raise RenderError("invalid_value", "clave q de simple_dict no soportada")


def _scratchpad_dict_values(text, q_types):
    text = text.strip()
    if not q_types:
        if text in {"", "()"}:
            return []
        raise RenderError("invalid_value", "simple_dict vacío tiene valores inesperados")
    wrapped = _q_unwrap(text)
    if wrapped is not None:
        items = _split_q_top_level(wrapped, ";") if wrapped.strip() else []
        if len(items) == len(q_types):
            return items
        if len(q_types) == 1:
            return [wrapped]
        raise RenderError("invalid_value", "cantidad de valores q de simple_dict no coincide con table_schema")
    if text.startswith(","):
        text = text[1:].strip()
    if len(q_types) == 1:
        return [text]
    q_types_abs = {abs(q_type) for q_type in q_types}
    if len(q_types_abs) == 1 and q_types[0] < 0 and all(q_type < 0 for q_type in q_types):
        q_type = next(iter(q_types_abs))
        if q_type == 11:
            items = _q_symbol_list_items(text)
        elif q_type == 10:
            items = list(_q_string(text))
        elif q_type == 1:
            match = re.fullmatch(r"([01]+)b", text)
            if not match:
                raise RenderError("invalid_value", "vector boolean q de simple_dict no soportado")
            items = [bit == "1" for bit in match.group(1)]
        else:
            items = text.split()
        if len(items) == len(q_types):
            return items
    raise RenderError("invalid_value", "valores q de simple_dict no coinciden con table_schema")


def _qsql_simple_list(value, q_type):
    if q_type == 1 and isinstance(value, str):
        match = re.fullmatch(r"([01]*)b", value.strip())
        if match:
            return [bit == "1" for bit in match.group(1)]
    if q_type == 10:
        if isinstance(value, str):
            return value
        if isinstance(value, (list, tuple)) and all(isinstance(char, str) and len(char) == 1 for char in value):
            return "".join(value)
        raise RenderError("invalid_value", "simple_list q char debe ser un string o vector de chars")
    if q_type == 11 and isinstance(value, str):
        return [value]
    if isinstance(value, (list, tuple)):
        return list(value)
    if isinstance(value, Mapping):
        raise RenderError("invalid_value", "response.value de simple_list debe contener elementos escalares")
    return [value]


# ponytail: type-directed q literal parsing only; add forms as Scratchpad shapes are observed.
def _scratchpad_simple_list(value, q_type):
    if not isinstance(value, str):
        raise RenderError("invalid_value", "response.value de Scratchpad simple_list debe ser texto q")
    text = value.strip()
    if q_type == 10:
        return _q_string(text)
    if text.startswith(","):
        text = text[1:].strip()
    if not text or text.startswith("0#"):
        return []
    if q_type == 11:
        return _q_symbol_list_items(text)
    if q_type == 1:
        match = re.fullmatch(r"([01]*)b", text)
        if match:
            return [item == "1" for item in match.group(1)]
        raise RenderError("invalid_value", "vector boolean q de Scratchpad no soportado")
    if q_type in {2, 4}:
        return text.split()
    return text.split()


def _q_symbol_list_items(text):
    if text.startswith(","):
        text = text[1:].strip()
    if text in {"", "symbol$()", "`symbol$()"}:
        return []
    symbols = []
    position = 0
    while position < len(text):
        while position < len(text) and text[position].isspace():
            position += 1
        if position == len(text):
            break
        if text[position] != "`":
            raise RenderError("invalid_value", "vector symbol q de Scratchpad no soportado")
        position += 1
        start = position
        while position < len(text) and not text[position].isspace() and text[position] != "`":
            position += 1
        symbol = text[start:position]
        if "\\" in symbol:
            raise RenderError("invalid_value", "symbol q con escapes no soportado")
        symbols.append(symbol)
    return symbols


def _pretty_string(value):
    return json.dumps(value, ensure_ascii=False)[1:-1]


def _q_integer(value, q_type):
    suffixes = {5: "h", 6: "i", 7: "j"}
    if value is None:
        raise RenderError("unsupported_value", "null q inesperado para conversión entera")
    if isinstance(value, bool):
        raise RenderError("invalid_value", "bool no coincide con un tipo entero q")
    if isinstance(value, str):
        token = value.strip()
        if token and token[-1] in "hij":
            if token[-1] != suffixes[q_type]:
                raise RenderError("invalid_value", "literal entero q no coincide con table_schema")
            token = token[:-1]
        if not re.fullmatch(r"[+-]?\d+", token):
            raise RenderError("invalid_value", "valor de simple_list no coincide con un tipo entero q")
        try:
            value = int(token)
        except ValueError as exc:
            raise RenderError("invalid_value", "valor de simple_list fuera del rango entero q") from exc
    if not isinstance(value, int):
        raise RenderError("invalid_value", "valor de simple_list no coincide con un tipo entero q")
    bits = {5: 16, 6: 32, 7: 64}[q_type]
    return _checked_q_integer(value, bits)


def _q_float(value, q_type):
    suffix = {8: "e", 9: "f"}[q_type]
    if value is None:
        raise RenderError("unsupported_value", "null q inesperado para conversión decimal")
    if isinstance(value, bool):
        raise RenderError("invalid_value", "bool no coincide con un tipo decimal q")
    if isinstance(value, str):
        token = value.strip()
        if token and token[-1] in "ef":
            if token[-1] != suffix:
                raise RenderError("invalid_value", "literal decimal q no coincide con table_schema")
            token = token[:-1]
        try:
            value = float(token)
        except ValueError as exc:
            raise RenderError("invalid_value", "valor de simple_list no coincide con un tipo decimal q") from exc
    if not isinstance(value, (int, float)):
        raise RenderError("invalid_value", "valor de simple_list no coincide con un tipo decimal q")
    try:
        value = float(value)
    except OverflowError as exc:
        raise RenderError("invalid_value", "valor de simple_list fuera del rango decimal q") from exc
    if not math.isfinite(value):
        raise RenderError("unsupported_value", "sentinel q inesperado para conversión decimal")
    return value


def _checked_q_integer(value, bits):
    minimum = -(1 << (bits - 1))
    maximum = (1 << (bits - 1)) - 1
    if not minimum <= value <= maximum:
        raise RenderError("invalid_value", "valor entero fuera del rango q")
    if value in {minimum, minimum + 1, maximum}:
        raise RenderError("unsupported_value", "sentinel q inesperado para conversión entera")
    return value


def _q_month(value):
    special, normalized = _q_special(value, 13)
    if special:
        return normalized
    if isinstance(value, str):
        text = value.strip()
        match = re.fullmatch(r"(\d{4})[.-](\d{2})(?:[.-]\d{2})?m?", text)
        if match:
            try:
                return date(int(match.group(1)), int(match.group(2)), 1).isoformat()
            except ValueError as exc:
                raise RenderError("invalid_value", "mes q inválido") from exc
    months = _q_temporal_integer(value, 13)
    year, month = divmod(months, 12)
    try:
        return date(2000 + year, month + 1, 1).isoformat()
    except (OverflowError, ValueError) as exc:
        raise RenderError("invalid_value", "mes q fuera del rango de fecha soportado") from exc


def _q_date(value):
    special, normalized = _q_special(value, 14)
    if special:
        return normalized
    if isinstance(value, str):
        try:
            return date.fromisoformat(value.strip().replace(".", "-")).isoformat()
        except ValueError:
            pass
    days = _q_temporal_integer(value, 14)
    try:
        return (date(2000, 1, 1) + timedelta(days=days)).isoformat()
    except (OverflowError, ValueError) as exc:
        raise RenderError("invalid_value", "fecha q fuera del rango de fecha soportado") from exc


def _q_timestamp(value):
    special, normalized = _q_special(value, 12)
    if special:
        return normalized
    if isinstance(value, str):
        parsed = _parse_q_datetime(value, 12)
        if parsed is not None:
            dt, fraction = parsed
            return dt.strftime("%Y-%m-%dT%H:%M:%S") + f".{int(fraction.ljust(9, '0') or '0'):09d}"
    nanoseconds = _q_temporal_integer(value, 12)
    seconds, fraction = divmod(nanoseconds, 1_000_000_000)
    try:
        dt = _Q_EPOCH + timedelta(seconds=seconds)
    except (OverflowError, ValueError) as exc:
        raise RenderError("invalid_value", "timestamp q fuera del rango de fecha soportado") from exc
    return dt.strftime("%Y-%m-%dT%H:%M:%S") + f".{fraction:09d}"


def _q_datetime(value):
    special, normalized = _q_special(value, 15)
    if special:
        return normalized
    if isinstance(value, str):
        parsed = _parse_q_datetime(value, 15)
        if parsed is not None:
            dt, fraction = parsed
            if len(fraction) > 3 and fraction[3:].strip("0"):
                raise RenderError("invalid_value", "datetime q admite como máximo precisión de milisegundos")
            millis = int((fraction[:3]).ljust(3, "0") or "0")
            return dt.replace(microsecond=millis * 1000).isoformat(timespec="milliseconds")
        try:
            value = float(value.strip())
        except ValueError:
            raise RenderError("invalid_value", "datetime q debe ser número de días o literal q") from None
    if isinstance(value, bool) or not isinstance(value, (int, float)):
        raise RenderError("invalid_value", "datetime q debe ser número de días o literal q")
    try:
        days = float(value)
    except OverflowError as exc:
        raise RenderError("invalid_value", "datetime q fuera del rango de fecha soportado") from exc
    if not math.isfinite(days):
        raise RenderError("unsupported_value", "sentinel q inesperado para conversión datetime")
    try:
        milliseconds = round(days * 86_400_000)
        return (_Q_EPOCH + timedelta(milliseconds=milliseconds)).isoformat(timespec="milliseconds")
    except (OverflowError, ValueError) as exc:
        raise RenderError("invalid_value", "datetime q fuera del rango de fecha soportado") from exc


def _parse_q_datetime(value, q_type):
    match = re.fullmatch(
        r"(\d{4})[.-](\d{2})[.-](\d{2})[DT](\d{2}):(\d{2}):(\d{2})(?:\.(\d+))?",
        value.strip(),
    )
    if not match:
        return None
    year, month, day, hour, minute, second = map(int, match.groups()[:6])
    fraction = match.group(7) or ""
    if q_type == 12 and len(fraction) > 9:
        raise RenderError("invalid_value", "timestamp q admite como máximo precisión de nanosegundos")
    try:
        return datetime(year, month, day, hour, minute, second), fraction
    except ValueError as exc:
        raise RenderError("invalid_value", "datetime q inválido") from exc


def _q_temporal_integer(value, q_type):
    bits = {12: 64, 13: 32, 14: 32, 16: 64, 17: 32, 18: 32, 19: 32}[q_type]
    if value is None:
        raise RenderError("unsupported_value", "null q inesperado para conversión temporal")
    if isinstance(value, bool):
        raise RenderError("invalid_value", "bool no coincide con un tipo temporal q")
    if isinstance(value, str) and re.fullmatch(r"[+-]?\d+", value.strip()):
        try:
            value = int(value)
        except ValueError as exc:
            raise RenderError("invalid_value", "valor temporal q fuera del rango entero") from exc
    if not isinstance(value, int):
        raise RenderError("invalid_value", "valor de simple_list no coincide con un tipo temporal q")
    return _checked_q_integer(value, bits)


def _q_timespan(value):
    special, normalized = _q_special(value, 16)
    if special:
        return normalized
    if isinstance(value, str):
        match = re.fullmatch(r"(-?)(\d+)D(\d{2}):(\d{2}):(\d{2})(?:\.(\d{1,9}))?", value.strip())
        if match:
            sign, days, hours, minutes, seconds, fraction = match.groups()
            hours, minutes, seconds = int(hours), int(minutes), int(seconds)
            if hours > 23 or minutes > 59 or seconds > 59:
                raise RenderError("invalid_value", "duration q inválida")
            try:
                nanoseconds = (
                    ((int(days) * 24 + hours) * 60 + minutes) * 60 + seconds
                ) * 1_000_000_000 + int((fraction or "").ljust(9, "0") or "0")
            except ValueError as exc:
                raise RenderError("invalid_value", "duration q fuera del rango entero soportado") from exc
            if sign == "-":
                nanoseconds = -nanoseconds
        else:
            nanoseconds = _q_temporal_integer(value, 16)
    else:
        nanoseconds = _q_temporal_integer(value, 16)
    nanoseconds = _checked_q_integer(nanoseconds, 64)
    sign = "-" if nanoseconds < 0 else ""
    days, remainder = divmod(abs(nanoseconds), 86_400_000_000_000)
    hours, remainder = divmod(remainder, 3_600_000_000_000)
    minutes, remainder = divmod(remainder, 60_000_000_000)
    seconds, fraction = divmod(remainder, 1_000_000_000)
    return f"{sign}{days}D{hours:02d}:{minutes:02d}:{seconds:02d}.{fraction:09d}"


def _q_time_of_day(value, q_type):
    special, normalized = _q_special(value, q_type)
    if special:
        return normalized
    if isinstance(value, str):
        text = value.strip()
        pattern = {
            17: r"(\d{2}):(\d{2})",
            18: r"(\d{2}):(\d{2}):(\d{2})",
            19: r"(\d{2}):(\d{2}):(\d{2})\.(\d{1,3})",
        }[q_type]
        match = re.fullmatch(pattern, text)
        if not match:
            units = _q_temporal_integer(value, q_type)
        else:
            parts = [int(part) for part in match.groups()]
            if q_type == 17:
                hours, minutes = parts
                if hours > 23 or minutes > 59:
                    raise RenderError("invalid_value", "minute q fuera del día")
                units = hours * 60 + minutes
            elif q_type == 18:
                hours, minutes, seconds = parts
                if hours > 23 or minutes > 59 or seconds > 59:
                    raise RenderError("invalid_value", "second q fuera del día")
                units = (hours * 60 + minutes) * 60 + seconds
            else:
                hours, minutes, seconds, millis = parts
                if hours > 23 or minutes > 59 or seconds > 59:
                    raise RenderError("invalid_value", "time q fuera del día")
                units = ((hours * 60 + minutes) * 60 + seconds) * 1000 + millis * (10 ** (3 - len(match.group(4))))
    else:
        units = _q_temporal_integer(value, q_type)

    limits = {17: 24 * 60, 18: 24 * 60 * 60, 19: 24 * 60 * 60 * 1000}
    if not 0 <= units < limits[q_type]:
        raise RenderError("invalid_value", "hora q fuera del día")
    if q_type == 17:
        return f"{units // 60:02d}:{units % 60:02d}"
    if q_type == 18:
        hours, remainder = divmod(units, 3600)
        minutes, seconds = divmod(remainder, 60)
        return f"{hours:02d}:{minutes:02d}:{seconds:02d}"
    hours, remainder = divmod(units, 3_600_000)
    minutes, remainder = divmod(remainder, 60_000)
    seconds, millis = divmod(remainder, 1000)
    return f"{hours:02d}:{minutes:02d}:{seconds:02d}.{millis:03d}"


def _table_columns(schema):
    if not isinstance(schema, Mapping):
        raise RenderError("invalid_envelope", "table_schema debe ser un mapping columna:tipo_q")
    columns = list(schema.items())
    for name, q_type in columns:
        if not isinstance(name, str) or not isinstance(q_type, str):
            raise RenderError("invalid_envelope", "table_schema requiere nombres y tipos de texto")
        if q_type not in _TABLE_TYPES:
            raise RenderError("unsupported_type", f"tipo q de tabla no soportado: {q_type!r}")
    return columns


def _scratchpad_table_rows(value, columns):
    if not isinstance(value, str):
        raise RenderError("invalid_value", "response.value de Scratchpad simple_table debe ser texto q")
    text = value.strip()
    if not text.startswith("+"):
        raise RenderError("invalid_value", "tabla Scratchpad debe tener la forma q +diccionario")

    dictionary = _split_q_top_level(text[1:].strip(), "!")
    if len(dictionary) != 2:
        raise RenderError("invalid_value", "tabla Scratchpad debe contener un diccionario q")
    keys_text, values_text = dictionary
    if keys_text.startswith("(,") and keys_text.endswith(")"):
        # q enlista clave y valor cuando la tabla tiene una sola columna.
        keys_text = keys_text[2:-1]
        values_text = values_text[1:] if values_text.startswith(",") else values_text
    names = _q_symbol_vector(keys_text)
    schema_names = [name for name, _ in columns]
    if len(names) != len(set(names)) or set(names) != set(schema_names):
        raise RenderError("invalid_value", "columnas q de Scratchpad no coinciden con table_schema")

    if len(names) == 1:
        column_texts = [values_text]
    else:
        values_text = _q_unwrap(values_text)
        if values_text is None:
            raise RenderError("invalid_value", "tabla Scratchpad debe agrupar sus columnas")
        column_texts = _split_q_top_level(values_text, ";")
    if len(column_texts) != len(names):
        raise RenderError("invalid_value", "cantidad de columnas q Scratchpad no coincide con table_schema")

    types = dict(columns)
    by_name = {
        name: _scratchpad_column(column_text, types[name])
        for name, column_text in zip(names, column_texts)
    }
    lengths = {len(values) for values in by_name.values()}
    if len(lengths) > 1:
        raise RenderError("invalid_value", "columnas q Scratchpad tienen distinta cantidad de filas")
    row_count = lengths.pop() if lengths else 0
    return [{name: by_name[name][row] for name in schema_names} for row in range(row_count)]


# ponytail: accepts q's flip-dictionary table literal only; extend when another Scratchpad text form is observed.
def _scratchpad_column(text, q_type):
    text = text.strip()
    if text.startswith(","):
        text = text[1:].strip()
    if _Q_EMPTY_COLUMN_RE.fullmatch(text):
        return []
    if q_type == "C":
        wrapped = _q_unwrap(text)
        items = _split_q_top_level(wrapped, ";") if wrapped is not None else [text]
        return [_q_string(item) for item in items]
    if q_type == "c":
        wrapped = _q_unwrap(text)
        return list(_q_string(wrapped if wrapped is not None else text))
    if q_type == "s":
        wrapped = _q_unwrap(text)
        return _q_symbol_list_items(wrapped if wrapped is not None else text)
    if q_type == "b":
        wrapped = _q_unwrap(text)
        match = re.fullmatch(r"([01]*)b", wrapped if wrapped is not None else text)
        if not match:
            raise RenderError("invalid_value", "vector boolean q de Scratchpad no soportado")
        return [bit == "1" for bit in match.group(1)]
    if q_type == "g":
        wrapped = _q_unwrap(text)
        return (wrapped if wrapped is not None else text).split()
    if q_type in {"x", "h", "i", "j", "e", "f", "m", "d", "p", "z", "n", "u", "v", "t"}:
        wrapped = _q_unwrap(text)
        return (wrapped if wrapped is not None else text).split()
    raise RenderError("unsupported_type", f"tipo q de tabla no soportado: {q_type!r}")


def _q_string(text):
    try:
        value = json.loads(text.strip())
    except json.JSONDecodeError as exc:
        raise RenderError("invalid_value", "literal string q de Scratchpad inválida") from exc
    if not isinstance(value, str):
        raise RenderError("invalid_value", "literal string q de Scratchpad inválida")
    return value


def _q_symbol_vector(text):
    names = []
    position = 0
    while position < len(text):
        if text[position].isspace():
            position += 1
            continue
        match = re.match(r"`([A-Za-z0-9_.-]+)", text[position:])
        if not match:
            raise RenderError("invalid_value", "vector symbol q de Scratchpad no soportado")
        names.append(match.group(1))
        position += match.end()
    if not names:
        raise RenderError("invalid_value", "vector symbol q de Scratchpad vacío")
    return names


def _q_unwrap(text):
    if not text.startswith("(") or not text.endswith(")"):
        return None
    depth = 0
    quoted = escaped = False
    for index, char in enumerate(text):
        if quoted:
            if escaped:
                escaped = False
            elif char == "\\":
                escaped = True
            elif char == '"':
                quoted = False
            continue
        if char == '"':
            quoted = True
        elif char == "(":
            depth += 1
        elif char == ")":
            depth -= 1
            if depth == 0 and index != len(text) - 1:
                return None
            if depth < 0:
                return None
    return text[1:-1] if depth == 0 and not quoted else None


def _split_q_top_level(text, separator):
    pairs = {")": "(", "]": "[", "}": "{"}
    opening = set(pairs.values())
    stack = []
    quoted = escaped = False
    parts = []
    start = 0
    for index, char in enumerate(text):
        if quoted:
            if escaped:
                escaped = False
            elif char == "\\":
                escaped = True
            elif char == '"':
                quoted = False
            continue
        if char == '"':
            quoted = True
        elif char in opening:
            stack.append(char)
        elif char in pairs:
            if not stack or stack.pop() != pairs[char]:
                raise RenderError("invalid_value", "delimitadores q de Scratchpad desbalanceados")
        elif char == separator and not stack:
            parts.append(text[start:index].strip())
            start = index + 1
    if quoted or stack:
        raise RenderError("invalid_value", "delimitadores q de Scratchpad desbalanceados")
    parts.append(text[start:].strip())
    return parts


def _table_rows(value, columns):
    if not isinstance(value, list):
        raise RenderError("invalid_value", "response.value de simple_table debe ser una lista de filas")
    names = [name for name, _ in columns]
    expected = set(names)
    if value and any(q_type == " " for _, q_type in columns):
        raise RenderError("unsupported_type", "columna sin tipo q en una tabla con filas")
    rows = []
    for index, row in enumerate(value):
        if not isinstance(row, Mapping) or set(row) != expected:
            raise RenderError("invalid_value", f"fila {index} no coincide con table_schema")
        ordered = {}
        for name, q_type in columns:
            cell = row[name]
            if cell is not None and not isinstance(cell, (str, int, float)):
                raise RenderError("invalid_value", f"celda {name!r} de fila {index} no es escalar")
            ordered[name] = _table_cell(cell, q_type, name, index)
        rows.append(ordered)
    return rows


def _table_cell(value, q_type, column, row):
    if q_type == "C":
        if value is not None and not isinstance(value, str):
            raise RenderError("invalid_value", f"celda {column!r} de fila {row} debe ser string")
        return value
    try:
        return _normalize_q_scalar(value, _Q_TABLE_CODES[q_type])
    except RenderError as exc:
        raise RenderError(exc.code, f"celda {column!r} de fila {row}: {exc.message}") from exc


def _csv(rows, columns, separator):
    names = [name for name, _ in columns]
    return _write_csv([names, *[[_csv_scalar(row[name]) for name in names] for row in rows]], separator)


def _yaml(value):
    try:
        import yaml
    except ImportError as exc:
        raise RenderError("yaml_unavailable", "instala PyYAML para usar output_format=yaml") from exc
    try:
        text = yaml.safe_dump(value, allow_unicode=True, default_flow_style=False, sort_keys=False)
    except (yaml.YAMLError, TypeError, ValueError, RecursionError) as exc:
        raise RenderError("invalid_value", "response.value no se puede serializar como YAML") from exc
    return text if text.endswith("\n") else text + "\n"
