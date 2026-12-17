"""Recupera de los logs del pod lo que una query imprime (show, -1, 0N!, -2).

Esas líneas llegan a los logs sin `corr` ni hora, así que se delimitan con
marcadores únicos impresos antes y después de la query. Módulo puro, sin HTTP
ni lectura del entorno.
"""

import re
import uuid
from dataclasses import dataclass
from typing import Any, List, Optional, Tuple


_MARK_RE = re.compile(r'-1"(CKI[BE]_[0-9a-f]{32})"; -2"\1"; ?')


def _print_statement(mark: str) -> str:
    # stdout y stderr llegan al log por separado: cada uno necesita su marcador.
    return f'-1"{mark}"; -2"{mark}"; '


@dataclass(frozen=True)
class Marks:
    """Marcadores de una ejecución y las sentencias q que los imprimen."""

    begin: str
    end: str

    @property
    def print_begin(self) -> str:
        return _print_statement(self.begin)

    @property
    def print_end(self) -> str:
        return _print_statement(self.end)


def new_marks() -> Marks:
    run_id = uuid.uuid4().hex
    return Marks(f"CKIB_{run_id}", f"CKIE_{run_id}")


def mark_file_query(query: str, marks: Marks) -> Tuple[str, int]:
    """Rodea un fichero QSQL con los marcadores; devuelve también dónde empieza.

    Van en líneas propias: si compartieran línea, un comentario `/` inicial o
    final anularía parte de la query. El `;` separa el marcador final de una
    última sentencia que no lo lleve.
    """
    prefix = marks.print_begin + "\n"
    return prefix + query + "\n; " + marks.print_end, len(prefix)


def strip_marks(code: str, caret: Optional[int] = None) -> Tuple[str, Optional[int]]:
    """Quita de un texto q las sentencias de los marcadores y recoloca el caret."""
    if caret is not None:
        caret -= sum(
            min(match.end(), caret) - match.start()
            for match in _MARK_RE.finditer(code)
            if match.start() < caret
        )
    return _MARK_RE.sub("", code), caret


def strip_marks_deep(value: Any) -> Any:
    """Como strip_marks, para todos los textos de un JSON."""
    if isinstance(value, str):
        return strip_marks(value)[0]
    if isinstance(value, list):
        return [strip_marks_deep(item) for item in value]
    if isinstance(value, dict):
        return {key: strip_marks_deep(item) for key, item in value.items()}
    return value


def extract_prints(entries: Any, marks: Marks, log_corr: Optional[str] = None) -> Tuple[List[str], bool]:
    """Devuelve las líneas impresas y si los logs ya están completos.

    Están completos al ver los dos marcadores finales o el error de KX con el
    `log_corr` de la query: una query que falla no llega a imprimir el final.
    """
    lines: List[str] = []
    started = False
    ends = 0
    for entry in entries if isinstance(entries, list) else ():
        if not isinstance(entry, dict) or not isinstance(entry.get("message"), str):
            continue
        message = entry["message"]
        if entry.get("time"):
            # Log propio de KX, no un print. Su texto puede citar los marcadores.
            if log_corr and entry.get("corr") == log_corr and entry.get("level") == "ERROR":
                return lines, True
            continue
        if marks.begin in message:
            started = True
            message = message.split(marks.begin, 1)[1]
            if not message:
                continue
        if marks.end in message:
            # `1"texto"` no salta de línea: el marcador queda pegado detrás.
            message = message.split(marks.end, 1)[0]
            ends += 1
            if started and message:
                lines.append(message)
            if ends == 2:
                return lines, True
            continue
        if started:
            lines.append(message)
    return lines, False
