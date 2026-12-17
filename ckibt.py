"""Parsea, limpia y renderiza backtraces de q."""

import re
from dataclasses import dataclass
from typing import Any, Dict, List, Optional, Tuple

from ckipr import strip_marks


Frame = Dict[str, Any]


@dataclass(frozen=True)
class QueryMap:
    """Mapa de offsets entre la consulta envuelta y la original."""

    wrapped: str
    original: str
    segments: tuple

    def to_original(self, wrapped_offset: int) -> Optional[int]:
        """Traduce un offset si cae dentro de un segmento de usuario."""
        if isinstance(wrapped_offset, bool) or not isinstance(wrapped_offset, int):
            return None
        try:
            segments = iter(self.segments)
        except TypeError:
            return None
        for segment in segments:
            try:
                wrapped_start, original_start, length = segment
                values = (wrapped_start, original_start, length)
            except (TypeError, ValueError):
                continue
            if not all(isinstance(value, int) and not isinstance(value, bool) for value in values):
                continue
            if length > 0 and wrapped_start <= wrapped_offset < wrapped_start + length:
                return original_start + wrapped_offset - wrapped_start
        return None


_DAP_PREFIX_RE = re.compile(r"^\[dap-[^\]]+\][ \t]*")
_DAP_FRAME_RE = re.compile(r"^(?P<indent> {2,})\[(?P<index>\d+)\](?P<sep>[ \t]*)(?P<tail>.*)$")
_CARET_RE = re.compile(r"^([ \t]*)\^$")


def frames_from_scratchpad(stacktrace: Any) -> Optional[List[Frame]]:
    """Convierte el stacktrace JSON de Scratchpad a marcos q."""
    if not isinstance(stacktrace, list):
        return None
    frames = []
    for item in stacktrace:
        if not isinstance(item, dict):
            return None
        name = item.get("name")
        parts = item.get("text")
        if "name" not in item or not isinstance(name, (str, type(None))):
            return None
        if "isNested" not in item or not isinstance(item["isNested"], bool):
            return None
        if not isinstance(parts, (list, tuple)) or len(parts) != 2:
            return None
        if not all(isinstance(part, str) for part in parts):
            return None
        frames.append({"name": name, "code": parts[0] + parts[1], "caret": len(parts[0])})
    return frames


def frames_from_dap_logs(entries: Any) -> Optional[List[Frame]]:
    """Extrae los marcos del mensaje Backtrace de los logs del DAP."""
    if not isinstance(entries, list):
        return None
    for entry in entries:
        if not isinstance(entry, dict) or not isinstance(entry.get("message"), str):
            continue
        message = _DAP_PREFIX_RE.sub("", entry["message"], count=1)
        marker = message.find("Backtrace:")
        if marker < 0:
            continue
        payload = message[marker + len("Backtrace:") :]
        if payload.startswith("\r\n"):
            payload = payload[2:]
        elif payload.startswith("\n"):
            payload = payload[1:]
        frames = _parse_dap_payload(payload)
        if frames is not None:
            return frames
    return None


def _parse_dap_payload(payload: str) -> Optional[List[Frame]]:
    lines = payload.splitlines()
    headers = []
    for index, line in enumerate(lines):
        match = _DAP_FRAME_RE.match(line)
        if match:
            headers.append((index, match))
    if not headers:
        return None

    frames = []
    for header_index, (line_index, match) in enumerate(headers):
        end = headers[header_index + 1][0] if header_index + 1 < len(headers) else len(lines)
        body = lines[line_index + 1 : end]
        frame = _parse_dap_frame(match.group("tail"), body, match.start("tail"))
        if frame is None:
            return None
        frames.append(frame)
    return frames


def _parse_dap_frame(tail: str, body: List[str], source_column: int) -> Optional[Frame]:
    """Parsea un marco del log: la cabecera `[N] <tail>` más sus líneas siguientes.

    Formatos reales de KX: código de una línea (`[12] {x+`a}`), query decorada
    (`[11] {` … `}`, que clean_frames desenvuelve) y query multilínea sin
    decoración (`[11] ` con el código en las líneas siguientes). La línea con
    solo `^` marca la columna del error en la línea anterior y no es código.
    """
    lines = [tail] + list(body)
    caret_index = None
    for index, line in enumerate(lines[1:], start=1):
        if _CARET_RE.match(line):
            caret_index = index
            break

    code_lines = lines if caret_index is None else lines[:caret_index] + lines[caret_index + 1 :]
    while code_lines and not code_lines[-1].strip():
        code_lines.pop()
    bare = not tail.strip()
    if bare:
        code_lines = code_lines[1:]
    code = "\n".join(code_lines)
    if not code.strip():
        return None
    if caret_index is None:
        return {"name": None, "code": code, "caret": None}

    column = len(_CARET_RE.match(lines[caret_index]).group(1).expandtabs())
    if caret_index == 1:
        if bare:
            return None
        column -= source_column
    if column < 0 or column > len(lines[caret_index - 1]):
        return None
    first_code_line = 1 if bare else 0
    caret = sum(len(line) + 1 for line in lines[first_code_line : caret_index - 1]) + column
    return {"name": None, "code": code, "caret": caret}


def clean_frames(frames: Any, query_map: Optional[QueryMap]) -> List[Frame]:
    """Quita la maquinaria KX/cki y recoloca el caret sobre la consulta.

    q solo muestra una ventana de ±1 línea alrededor del error, y `.kxi.qsql`
    evalúa la query como `{\n<query>\n}`. Por eso el marco más externo se
    localiza dentro de esa fuente y se sustituye por la query original completa.
    Los marcos internos se dejan tal como los muestra q.
    """
    if not isinstance(frames, (list, tuple)):
        return []
    candidates = []
    for item in frames:
        if not isinstance(item, dict):
            continue
        code = item.get("code")
        if not isinstance(code, str) or not code.strip():
            continue
        if code.strip() == "(.kxi.qsql)":
            break
        name = item.get("name")
        if not isinstance(name, (str, type(None))):
            name = None
        caret = item.get("caret")
        if isinstance(caret, bool) or not isinstance(caret, int) or not 0 <= caret <= len(code):
            caret = None
        candidates.append((name, code, caret))

    cleaned = []
    for index, (name, code, caret) in enumerate(candidates):
        if index == len(candidates) - 1:
            code, caret = _top_level_frame(code, caret, query_map)
        else:
            code = _original_inner_code(code, query_map)
        # Normalmente ya no quedan marcadores: el marco externo es la query original.
        code, caret = strip_marks(code, caret)
        if _is_helper_frame(name, code) or _has_helper_marker(name, code) or not code.strip():
            continue
        cleaned.append({"name": name, "code": code, "caret": caret})
    return cleaned


def _top_level_frame(code: str, caret: Optional[int], query_map: Any) -> Tuple[str, Optional[int]]:
    if _is_query_map(query_map):
        found, wrapped_caret = _locate_in_query(code, caret, query_map.wrapped)
        if found:
            if wrapped_caret is None:
                return query_map.original, None if caret is None else _expression_start(query_map)
            try:
                original_caret = query_map.to_original(wrapped_caret)
            except Exception:
                original_caret = None
            if original_caret is None:
                original_caret = _expression_start(query_map)
            return query_map.original, original_caret
    return _strip_log_decoration(code, caret)


def _original_inner_code(code: str, query_map: Any) -> str:
    """Recupera el texto original (saltos de línea incluidos) de un marco interno.

    El wrapper solo cambia `\r`/`\n` por espacios, sin mover posiciones: si el
    código aparece una única vez en la query enviada y entero dentro de un tramo
    del usuario, el texto original tiene la misma longitud y el caret no cambia.
    """
    if not _is_query_map(query_map) or query_map.wrapped == query_map.original:
        return code
    position = query_map.wrapped.find(code)
    if position < 0 or query_map.wrapped.find(code, position + 1) >= 0:
        return code
    try:
        start = query_map.to_original(position)
        end = query_map.to_original(position + len(code) - 1)
    except Exception:
        return code
    if start is None or end is None or end - start != len(code) - 1:
        return code
    original = query_map.original[start : end + 1]
    return original if original.replace("\r", " ").replace("\n", " ") == code else code


def _locate_in_query(code: str, caret: Optional[int], wrapped: str) -> Tuple[bool, Optional[int]]:
    """Busca la ventana mostrada por q en la fuente evaluada; devuelve el caret en `wrapped`."""
    if code == wrapped:
        return True, caret
    source = "{\n" + wrapped + "\n}"
    position = source.find(code)
    if position < 0 or source.find(code, position + 1) >= 0:
        return False, None
    if caret is None:
        return True, None
    offset = position + caret - 2
    return True, offset if 0 <= offset < len(wrapped) else None


def _strip_log_decoration(code: str, caret: Optional[int]) -> Tuple[str, Optional[int]]:
    if code.startswith("{\n"):
        code = code[2:]
        caret = None if caret is None or caret < 2 else caret - 2
    if code.endswith("\n}"):
        code = code[:-2]
    if caret is not None and caret > len(code):
        caret = None
    return code, caret


def _is_query_map(query_map: Any) -> bool:
    return (
        isinstance(getattr(query_map, "wrapped", None), str)
        and isinstance(getattr(query_map, "original", None), str)
        and callable(getattr(query_map, "to_original", None))
    )


def _expression_start(query_map: QueryMap) -> int:
    try:
        segment = query_map.segments[-1]
        offset = segment[1]
        if isinstance(offset, int) and not isinstance(offset, bool):
            return max(0, min(offset, len(query_map.original)))
    except (AttributeError, IndexError, TypeError):
        pass
    return 0


def _has_helper_marker(name: Any, code: str) -> bool:
    return (isinstance(name, str) and ".ckidl_" in name) or ".ckidl_" in code


def _is_helper_frame(name: Any, code: str) -> bool:
    if isinstance(name, str) and name.startswith(".ckidl_"):
        return True
    compact = re.sub(r"\s+", "", code)
    if compact.startswith("{[v]"):
        return (
            "t:typev;(t<0h)|((t>=1h)&(t<=19h))" in compact
            or "if[t<0h;:`atomic]" in compact
            or "if[98h=t;" in compact and "if[99h=t;" in compact
        )
    return False


def render_backtrace(frames: Any) -> str:
    """Renderiza como `.Q.sbt`, con `nombre:` y números desde el exterior."""
    if not isinstance(frames, (list, tuple)):
        return ""
    output = []
    valid_frames = [
        frame for frame in frames
        if isinstance(frame, dict) and isinstance(frame.get("code"), str) and frame["code"]
    ]
    for input_index, frame in enumerate(valid_frames):
        number = len(valid_frames) - input_index - 1
        code = frame["code"]
        name = frame.get("name") if isinstance(frame.get("name"), str) else ""
        name_prefix = name + ":" if name else ""
        caret = frame.get("caret")
        if isinstance(caret, bool) or not isinstance(caret, int) or not 0 <= caret <= len(code):
            caret = None

        visible = code.rstrip()
        if caret is None or caret <= len(visible):
            code = visible  # trailing newlines of a query file are not shown
        lines = re.split(r"\r\n|\r|\n", code)
        line_index, column = _line_column(code, caret) if caret is not None else (None, None)
        indent = len("  [{}] ".format(number)) + len(name_prefix)
        for index, line in enumerate(lines):
            output.append("  [{}] {}{}".format(number, name_prefix, line) if index == 0 else " " * indent + line)
            if index == line_index:
                output.append(" " * (indent + column) + "^")
    return "\n".join(output) + ("\n" if output else "")


def _line_column(code: str, offset: int) -> Tuple[int, int]:
    line_index = 0
    line_start = 0
    for match in re.finditer(r"\r\n|\r|\n", code):
        if match.end() > offset:
            break
        line_index += 1
        line_start = match.end()
    return line_index, offset - line_start


def build_backtrace(frames: Any, query_map: Optional[QueryMap], origin: str) -> Optional[Dict[str, Any]]:
    """Limpia y serializa el backtrace; devuelve None si no hay marcos."""
    if origin not in ("scratchpad_stacktrace", "observe_logs"):
        return None
    clean = clean_frames(frames, query_map)
    if not clean:
        return None
    return {"origin": origin, "frames": clean, "text": render_backtrace(clean)}
