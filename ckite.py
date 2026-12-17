#!/usr/bin/env python3
"""Execute remote QSQL or Scratchpad q with a selected output format."""

import argparse
import base64
import json
import math
import os
import re
import sys
import tempfile
import time
import uuid
from pathlib import Path
from urllib.error import HTTPError, URLError
from urllib.parse import urlencode, urlsplit
from urllib.request import Request, urlopen

import ckiopts
import ckipr
from ckiopts import DEFAULT_SERVER_TIMEOUT

MIN_SUPPORTED_VERSION = (1, 18, 0)
SCRATCHPAD_ENDPOINT = "scratchpadmanager/scratchpad/display"
VERSION_RE = re.compile(r"(\d+)\.(\d+)\.(\d+)")
SERVER_TIMEOUT_RE = re.compile(r"^Request timed out, timeout=([^,\s]+)")
# string da la definición completa de una lambda; .Q.s1 la cortaría a 2000 caracteres sin avisar.
CLASSIFICATION_HELPERS = '''.ckidl_.simple_value:{[v]
  t:type v;
  (t<0h) | ((t>=1h)&(t<=19h))
};
.ckidl_.classify:{[v]
  t:type v;
  if[t<0h; :`atomic];
  if[((t>=1h)&(t<=19h)); :`simple_list];
  if[98h=t;
    types:exec t from meta v;
    if[all types in "abcdefghijklmnopqrstuvwxyzC"; :`simple_table];
    :$[(all types in " abcdefghijklmnopqrstuvwxyzC") and 0=count v; `simple_table; `other]
  ];
  if[99h=t;
    vals:value v;
    if[all .ckidl_.simple_value each vals; :`simple_dict];
    children:.ckidl_.classify each vals;
    :$[all children in `atomic`simple_list`simple_dict`semi_simple_dict; `semi_simple_dict; `other]
  ];
  $[t>=100h; `function; `other]
};
.ckidl_.check_format:{[v]
  alias:.ckidl_.classify v;
  schema:type v;
  if[alias=`function; v:$[100h=schema; string v; .Q.s1 v]];
  if[alias=`simple_table;
    m:meta v;
    column_names:exec c from m;
    types:exec t from m;
    schema:column_names!(string each types)
  ];
  if[alias=`simple_dict;
    schema:(`$string each key v)!(type each value v)
  ];
  (v;alias;schema)
}'''


class CKIError(Exception):
    def __init__(self, message, response_body=None, stage="setup", kind="configuration"):
        super().__init__(message)
        self.response_body = response_body
        self.stage = stage
        self.kind = kind


class CKITimeout(CKIError):
    def __init__(self, message, response_body=None, stage="execution"):
        super().__init__(message, response_body, stage, kind="timeout")


class CKIPresentationError(Exception):
    def __init__(self, code, message):
        super().__init__(message)
        self.code = code
        self.message = message


def required_env(name):
    value = os.environ.get(name, "").strip()
    if not value:
        raise CKIError(f"falta la variable de entorno {name}")
    return value


def read_query_file(path):
    target = Path(path).expanduser()
    try:
        if not target.is_file():
            raise OSError
        query = target.read_bytes().decode("utf-8")
    except (OSError, UnicodeError):
        raise CKIError(f"no se pudo leer el archivo QSQL: {target}") from None
    if not query.strip():
        raise CKIError("el archivo QSQL está vacío")
    return query


def validate_host(host):
    parts = urlsplit(host)
    if (
        parts.scheme != "https"
        or not parts.hostname
        or parts.username
        or parts.password
        or parts.path not in ("", "/")
        or parts.query
        or parts.fragment
    ):
        raise CKIError("KX_HOST debe ser un origen HTTPS, por ejemplo https://kx.dev.example.com")
    return host.rstrip("/")


def qsql_server_timeout_message(method, path, body, timeout_target):
    if method != "POST" or not path.endswith("/qsql"):
        return None
    try:
        message = json.loads(body)["header"]["ai"]
    except (json.JSONDecodeError, KeyError, TypeError):
        return None
    match = SERVER_TIMEOUT_RE.match(message) if isinstance(message, str) else None
    return f"TIMEOUT: {match.group(1)} at {timeout_target}" if match else None


def request(
    host, token, method, path, client_timeout, server_timeout, timeout_target, payload=None, extra_headers=None,
    stage="execution",
):
    data = None if payload is None else json.dumps(payload, ensure_ascii=False).encode()
    req = Request(
        f"{host}/{path.lstrip('/')}",
        data=data,
        headers={
            **(extra_headers or {}),
            "Authorization": f"Bearer {token}",
            "Accept": "application/json",
            **({"Content-Type": "application/json"} if data is not None else {}),
        },
        method=method,
    )
    try:
        with urlopen(req, timeout=client_timeout) as response:
            return response.read()
    except HTTPError as exc:
        try:
            response_body = exc.read()
        finally:
            exc.close()
        body = response_body.decode("utf-8", "replace")
        server_timeout_message = qsql_server_timeout_message(method, path, body, timeout_target)
        if server_timeout_message:
            raise CKITimeout(server_timeout_message, response_body, stage=stage) from None
        raise CKIError(
            f"HTTP {exc.code}: {method} {path}", response_body, stage=stage, kind="http"
        ) from None
    except URLError as exc:
        if isinstance(exc.reason, TimeoutError):
            raise CKITimeout(
                client_timeout_message(client_timeout, server_timeout, timeout_target, method, path), stage=stage
            ) from None
        raise CKIError(
            f"{method} {path}: {exc.reason}", stage=stage, kind="transport"
        ) from None
    except TimeoutError:
        raise CKITimeout(
            client_timeout_message(client_timeout, server_timeout, timeout_target, method, path), stage=stage
        ) from None


BACKTRACE_LOG_BUDGET = 5.0


def fetch_backtrace_log(
    host, token, log_corr, client_timeout=4.0, retries=2, retry_delay=0.2, budget=BACKTRACE_LOG_BUDGET
):
    """Fetch DAP backtrace logs; observability failures must not mask query errors.

    All attempts and waits share ``budget`` seconds, so a slow or empty log endpoint
    delays the original error by at most that amount.
    """
    try:
        if not isinstance(log_corr, str) or not log_corr:
            return None
        path = "observe/v1/logs?" + urlencode(
            {"corr": log_corr, "sinceSeconds": 300, "search": "Backtrace"}
        )
        deadline = time.monotonic() + budget
        for attempt in range(retries + 1):
            remaining = deadline - time.monotonic()
            if remaining <= 0:
                return None
            attempt_timeout = min(client_timeout, remaining)
            try:
                body = request(
                    host,
                    token,
                    "GET",
                    path,
                    attempt_timeout,
                    attempt_timeout,
                    f"{host}::observe/v1/logs",
                    stage="execution",
                )
                entries = json.loads(body)
            except Exception:
                return None
            if isinstance(entries, list) and any(
                isinstance(entry, dict)
                and isinstance(entry.get("message"), str)
                and "Backtrace:" in entry["message"]
                for entry in entries
            ):
                return entries
            if attempt < retries:
                time.sleep(max(0.0, min(retry_delay, deadline - time.monotonic())))
    except Exception:
        return None
    return None


PRINTS_LOG_BUDGET = 5.0
PRINTS_RETRY_WINDOW = 1.0


class PrintCapture:
    """Recupera los prints de una ejecución a partir de los logs de su pod."""

    def __init__(self):
        self.marks = ckipr.new_marks()
        self.pod = None
        self.started = time.monotonic()

    def set_dap(self, dap):
        self.pod = dap.rsplit(":", 1)[0]

    def fetch(self, mode, response_body):
        """Best-effort: un fallo aquí nunca sustituye ni oculta el resultado."""
        try:
            deadline = time.monotonic() + PRINTS_LOG_BUDGET
            host = validate_host(required_env("KX_HOST"))
            token = required_env("KX_TOKEN")
            log_corr = None
            if mode == "scratchpad":
                if response_body is None:
                    return []  # Sin respuesta, la sesión puede seguir ocupada.
                self.pod = self._scratchpad_pod(host, token)
            elif not execution_succeeded(response_body or b"", mode):
                header = (response_value(response_body) or {}).get("header")
                log_corr = header.get("logCorr") if isinstance(header, dict) else None
            if not self.pod:
                return []
            return self._read_logs(host, token, log_corr, deadline)
        except Exception:
            return []

    def _scratchpad_pod(self, host, token):
        # Se ejecuta en la misma sesión, después de la query: su marcador final
        # cierra los prints también cuando la query ha fallado.
        body = post_scratchpad(
            host, token, self.marks.print_end + "string .z.h", PRINTS_LOG_BUDGET, PRINTS_LOG_BUDGET
        )
        return json.loads(body)["data"].strip().strip('"')

    def _read_logs(self, host, token, log_corr, deadline):
        lines = []
        retry_until = time.monotonic() + PRINTS_RETRY_WINDOW
        while True:
            now = time.monotonic()
            if now >= deadline:
                return lines
            path = "observe/v1/logs?" + urlencode({
                "pod": self.pod,
                "level": "INFO",
                "sinceSeconds": math.ceil(now - self.started) + 5,
            })
            try:
                body = request(
                    host, token, "GET", path, deadline - now, deadline - now, f"{host}::observe/v1/logs"
                )
                lines, complete = ckipr.extract_prints(json.loads(body), self.marks, log_corr)
            except Exception:
                return lines
            if complete or time.monotonic() >= retry_until:
                return lines
            time.sleep(0.2)


def write_prints(capture, mode, response_body):
    if capture is None:
        return
    lines = capture.fetch(mode, response_body)
    if lines:
        sys.stderr.write("\n".join(lines) + "\n")
        sys.stderr.flush()


def get_json(host, token, path, client_timeout, server_timeout, timeout_target):
    body = request(host, token, "GET", path, client_timeout, server_timeout, timeout_target, stage="discovery")
    try:
        return json.loads(body), body
    except (json.JSONDecodeError, UnicodeDecodeError):
        raise CKIError(f"respuesta JSON inválida de GET {path}", body, stage="discovery", kind="api") from None


def parse_version(raw):
    match = VERSION_RE.search(str(raw))
    if not match:
        raise CKIError(f"no se pudo leer la versión del host: {raw!r}", kind="api")
    return tuple(map(int, match.groups()))


def get_host_version(host, token, client_timeout, server_timeout, timeout_target):
    controller, body = get_json(host, token, "kxicontroller/config", client_timeout, server_timeout, timeout_target)
    if not isinstance(controller, dict):
        raise CKIError("respuesta inválida de GET kxicontroller/config", body, stage="discovery", kind="api")
    try:
        version = parse_version(controller.get("version", ""))
        require_supported_version(version)
    except CKIError as exc:
        raise CKIError(str(exc), body, stage="discovery", kind=exc.kind) from None
    return version


def require_supported_version(version):
    if version < MIN_SUPPORTED_VERSION:
        raise CKIError("este componente requiere un host >=1.18", kind="configuration")


def qsql_path(version):
    require_supported_version(version)
    return "servicegateway/qe/kxi/qsql"


def discover_routes(host, token, client_timeout, server_timeout, timeout_target):
    version = get_host_version(host, token, client_timeout, server_timeout, timeout_target)
    qsql_endpoint = qsql_path(version)

    config, body = get_json(host, token, "api/config", client_timeout, server_timeout, timeout_target)
    if not isinstance(config, dict) or config.get("queryEnvironmentsEnabled") is not True:
        raise CKIError(
            "este componente requiere queryEnvironmentsEnabled=true en KX_HOST",
            body,
            stage="discovery",
            kind="configuration",
        )

    return (
        "servicegateway/qe/api/v3/meta",
        qsql_endpoint,
    )


def fetch_metadata(host, token, path, client_timeout, server_timeout, timeout_target):
    body = request(
        host, token, "POST", path, client_timeout, server_timeout, timeout_target, {"advanced": True},
        stage="discovery",
    )
    try:
        return json.loads(body), body
    except (json.JSONDecodeError, UnicodeDecodeError):
        raise CKIError("respuesta JSON inválida de POST metadata", body, stage="discovery", kind="api") from None


def metadata_daps(metadata):
    if not isinstance(metadata, dict):
        raise CKIError("respuesta de metadata inválida: se esperaba un objeto JSON", kind="api")
    payload = metadata.get("payload")
    if not isinstance(payload, dict):
        raise CKIError("respuesta de metadata inválida: falta payload", kind="api")
    rows = payload.get("dap")
    if not isinstance(rows, list):
        raise CKIError("respuesta de metadata inválida: falta payload.dap[]", kind="api")
    return rows


def available_daps(metadata):
    return [
        {"assembly": row["assembly"], "instance": row["instance"], "dap": row["dap"]}
        for row in metadata_daps(metadata)
        if isinstance(row, dict)
        and all(
            isinstance(row.get(field), str) and row[field]
            for field in ("assembly", "instance", "dap")
        )
    ]


def resolve_dap(metadata, assembly, instance):
    if assembly.endswith("-qe"):
        raise CKIError("KX_ASSEMBLY debe ser el nombre base, sin el sufijo -qe")
    rows = metadata_daps(metadata)
    assembly_pattern = re.compile(re.escape(assembly) + r"(?:-qe)?")
    candidates = []
    for row in rows:
        if not isinstance(row, dict):
            continue
        name = row.get("assembly")
        dap = row.get("dap")
        if not isinstance(name, str) or not assembly_pattern.fullmatch(name):
            continue
        if row.get("instance") != instance or not isinstance(dap, str):
            continue
        dap_match = re.fullmatch(
            re.escape(name) + r"-dap-" + re.escape(instance) + r"-(?P<ordinal>[0-9]+):[0-9]+",
            dap,
        )
        if not dap_match:
            raise CKIError(f"respuesta de metadata inválida: formato de DAP inesperado: {dap!r}", kind="api")
        if dap_match.group("ordinal") == "0":
            candidates.append((name, dap))

    if len(candidates) != 1:
        values = ", ".join(dap for _, dap in candidates) or "ninguno"
        raise CKIError(
            f"se esperaba exactamente un DAP -0 para assembly={assembly!r}, "
            f"instance={instance!r}; encontrados: {values}"
        )
    return candidates[0]


def qsql_body(query, assembly, dap, server_timeout):
    return {
        "query": query,
        "scope": {
            "affinity": "soft",
            "assembly": assembly,
            "dap": dap,
        },
        "opts": {"timeout": math.ceil(server_timeout * 1000)},
    }


def scratchpad_body(expression, return_format="text"):
    return {
        "expression": expression,
        "language": "q",
        "context": ".",
        "sampleFn": "first",
        "sampleSize": 10000,
        "requestID": str(uuid.uuid4()),
        "returnFormat": return_format,
    }


# ponytail: tracks quotes/nesting only to find the final top-level statement; no general q parser.
def split_last_q_expression(query):
    query = query.strip()
    if not query:
        raise CKIError("la consulta está vacía")

    pairs = {")": "(", "]": "[", "}": "{"}
    opening = set(pairs.values())
    stack = []
    separators = []
    quoted = False
    escaped = False
    for index, char in enumerate(query):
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
            if stack and stack[-1] == pairs[char]:
                stack.pop()
            else:
                raise CKIError("delimitadores q desbalanceados")
        elif char == ";" and not stack:
            separators.append(index)

    if quoted or stack:
        raise CKIError("delimitadores q desbalanceados")
    while separators and not query[separators[-1] + 1 :].strip():
        query = query[: separators.pop()].rstrip()
    if separators:
        split_at = separators[-1]
        prefix = query[:split_at].strip()
        expression = query[split_at + 1 :].strip()
    else:
        prefix, expression = "", query
    if not expression:
        raise CKIError("la consulta no tiene una última expresión q")
    return prefix, expression


# ponytail: unique helpers avoid clobbering Scratchpad globals; old helpers remain in its persistent session.
def wrap_classification_query_mapped(query, suffix=None, marks=None):
    prefix, expression = split_last_q_expression(query)
    suffix = suffix or uuid.uuid4().hex[:12]
    namespace = f".ckidl_{suffix}"
    helpers = CLASSIFICATION_HELPERS
    if marks is not None:
        # check_format recibe la expresión ya evaluada: ahí terminan sus prints.
        # Tras el espacio: pegado al corchete, q lee `]-1` como una resta.
        check_format = ".ckidl_.check_format:{[v]\n  "
        helpers = marks.print_begin + helpers.replace(check_format, check_format + marks.print_end)
    helpers = helpers.replace(".ckidl_", namespace)
    normalized_helpers = helpers.replace("\r", " ").replace("\n", " ")
    parts = [normalized_helpers]
    segments = []
    cursor = len(normalized_helpers)

    if prefix:
        prefix_start = len(query) - len(query.lstrip())
        wrapped_start = cursor + 2
        parts.append(prefix.replace("\r", " ").replace("\n", " "))
        segments.append((wrapped_start, prefix_start, len(prefix)))
        cursor = wrapped_start + len(prefix)

    expression_prefix = f"{namespace}.check_format["
    expression_start = query.rfind(expression)
    if expression_start < 0:
        raise CKIError("no se pudo mapear la expresión q")
    wrapped_start = cursor + 2 + len(expression_prefix)
    parts.append(expression_prefix + expression.replace("\r", " ").replace("\n", " ") + "]")
    segments.append((wrapped_start, expression_start, len(expression)))

    wrapped = "; ".join(parts)
    try:
        from ckibt import QueryMap

        query_map = QueryMap(wrapped, query, tuple(segments))
    except Exception:
        # Missing backtrace support must not prevent the original query from running.
        query_map = None
    return wrapped, query_map


def file_query_map(wrapped, query, offset=0):
    """QueryMap for --file queries: lets the backtrace show the full original query."""
    try:
        from ckibt import QueryMap

        return QueryMap(wrapped, query, ((offset, 0, len(query)),))
    except Exception:
        return None


def identity_query_map(query):
    return file_query_map(query, query)


def wrap_classification_query(query, suffix=None):
    return wrap_classification_query_mapped(query, suffix)[0]


def scratchpad_username(token):
    try:
        payload = token.split(".")[1]
        claims = json.loads(base64.urlsafe_b64decode(payload + "=" * (-len(payload) % 4)))
    except (IndexError, ValueError, UnicodeDecodeError):
        raise CKIError("KX_TOKEN debe ser un JWT con el claim preferred_username para Scratchpad") from None
    username = claims.get("preferred_username") if isinstance(claims, dict) else None
    if (
        not isinstance(username, str)
        or not username.strip()
        or any(ord(char) < 32 or ord(char) == 127 for char in username)
    ):
        raise CKIError("KX_TOKEN debe ser un JWT con el claim preferred_username para Scratchpad")
    return username


def run(query, server_timeout=DEFAULT_SERVER_TIMEOUT, client_timeout=None, on_dap=None):
    host = validate_host(required_env("KX_HOST"))
    token = required_env("KX_TOKEN")
    assembly = required_env("KX_ASSEMBLY")
    instance = required_env("KX_INSTANCE")

    client_timeout = resolve_client_timeout(server_timeout, client_timeout)
    timeout_target = f"{host}::{assembly}-{instance}"
    meta_path, qsql_endpoint = discover_routes(host, token, client_timeout, server_timeout, timeout_target)
    metadata, meta_body = fetch_metadata(
        host, token, meta_path, client_timeout, server_timeout, timeout_target
    )

    try:
        resolved_assembly, dap = resolve_dap(metadata, assembly, instance)
    except CKIError as exc:
        raise CKIError(str(exc), meta_body, stage="discovery", kind=exc.kind) from None
    if on_dap is not None:
        on_dap(dap)
    body = qsql_body(query, resolved_assembly, dap, server_timeout)
    return request(host, token, "POST", qsql_endpoint, client_timeout, server_timeout, timeout_target, body)


def run_available_daps(server_timeout=DEFAULT_SERVER_TIMEOUT, client_timeout=None):
    host = validate_host(required_env("KX_HOST"))
    token = required_env("KX_TOKEN")
    client_timeout = resolve_client_timeout(server_timeout, client_timeout)
    timeout_target = f"{host}::available-daps"
    meta_path, _ = discover_routes(host, token, client_timeout, server_timeout, timeout_target)
    metadata, body = fetch_metadata(
        host, token, meta_path, client_timeout, server_timeout, timeout_target
    )
    try:
        return available_daps(metadata)
    except CKIError as exc:
        raise CKIError(str(exc), body, stage="discovery", kind=exc.kind) from None


# ponytail: q/text only, no cancellation; add Python/cancel when a CLI caller needs them.
def run_scratchpad(
    expression, server_timeout=DEFAULT_SERVER_TIMEOUT, client_timeout=None, return_format="text"
):
    host = validate_host(required_env("KX_HOST"))
    token = required_env("KX_TOKEN")
    scratchpad_username(token)
    client_timeout = resolve_client_timeout(server_timeout, client_timeout)
    get_host_version(host, token, client_timeout, server_timeout, f"{host}::scratchpad")
    return post_scratchpad(host, token, expression, server_timeout, client_timeout, return_format)


def post_scratchpad(host, token, expression, server_timeout, client_timeout, return_format="text"):
    return request(
        host,
        token,
        "POST",
        SCRATCHPAD_ENDPOINT,
        client_timeout,
        server_timeout,
        f"{host}::scratchpad",
        scratchpad_body(expression, return_format),
        {
            "username": scratchpad_username(token),
            "json": "true",
            # Scratchpad expects seconds here; QSQL's opts.timeout uses milliseconds.
            "timeout": str(server_timeout).removesuffix(".0"),
        },
    )


def resolve_client_timeout(server_timeout, client_timeout=None):
    return server_timeout + 5 if client_timeout is None else client_timeout


def client_timeout_message(client_timeout, server_timeout, timeout_target, method, path):
    message = f"TIMEOUT: {client_timeout:g}s at {timeout_target}"
    is_execution = path.endswith("/qsql") or path.rstrip("/") == SCRATCHPAD_ENDPOINT
    if method == "POST" and is_execution and client_timeout < server_timeout:
        message += f"; SERVER could still be running for at most {server_timeout - client_timeout:g}s"
    return message


def execution_succeeded(response, mode):
    try:
        result = json.loads(response)
    except (json.JSONDecodeError, UnicodeDecodeError):
        return False
    if not isinstance(result, dict):
        return False
    if mode == "scratchpad":
        return result.get("error") is False
    if mode == "qsql":
        header = result.get("header")
        rc = header.get("rc") if isinstance(header, dict) else None
        return isinstance(rc, (int, float)) and not isinstance(rc, bool) and rc == 0
    return False


def response_diagnostic(response, mode):
    if not response:
        return None
    try:
        result = json.loads(response)
    except (json.JSONDecodeError, UnicodeDecodeError):
        return None
    if not isinstance(result, dict):
        return None
    if mode == "scratchpad":
        diagnostic = result.get("errorMsg")
    else:
        header = result.get("header")
        diagnostic = header.get("ai") if isinstance(header, dict) else None
    return diagnostic.strip() if isinstance(diagnostic, str) and diagnostic.strip() else None


def response_value(response_body):
    if not response_body:
        return None
    try:
        return json.loads(response_body)
    except (json.JSONDecodeError, UnicodeDecodeError):
        return response_body.decode("utf-8", "replace")


def response_payload(response, source):
    if not isinstance(response, dict):
        return None
    return response.get("payload" if source == "qsql" else "data")


def cki_api_error(message, body):
    return CKIError(message, body, stage="execution", kind="api")


def split_q_top_level(text, separator, body):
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
                raise cki_api_error("Scratchpad text/schema q contiene delimitadores desbalanceados", body)
        elif char == separator and not stack:
            parts.append(text[start:index].strip())
            start = index + 1
    if quoted or stack:
        raise cki_api_error("Scratchpad text/schema q contiene delimitadores desbalanceados", body)
    parts.append(text[start:].strip())
    return parts


# ponytail: accepts symbol keys without whitespace; add q's escaped-symbol form if one is needed.
def parse_scratchpad_dict_schema(text, body):
    dictionary = split_q_top_level(text, "!", body)
    if len(dictionary) != 2:
        raise cki_api_error("table_schema q de simple_dict debe ser un diccionario", body)
    key_text, value_text = dictionary
    if key_text == "()":
        names = []
    else:
        if key_text.startswith("(") and key_text.endswith(")"):
            key_text = key_text[1:-1].strip()
        if key_text.startswith(","):
            key_text = key_text[1:].strip()
        if not key_text.startswith("`"):
            raise cki_api_error("claves q no soportadas en table_schema de simple_dict", body)
        names = key_text[1:].split("`")
        if any(not re.fullmatch(r"[A-Za-z0-9_.-]+", name) for name in names):
            raise cki_api_error("claves q no soportadas en table_schema de simple_dict", body)

    value_text = value_text.strip()
    if value_text == "()":
        types = []
    else:
        if value_text.startswith(","):
            value_text = value_text[1:].strip()
        types = []
        for item in value_text.split():
            match = re.fullmatch(r"(-?\d+)h?", item)
            if not match:
                raise cki_api_error("código q inválido en table_schema de simple_dict", body)
            types.append(int(match.group(1)))

    if not names and not types:
        return {}
    if len(names) != len(types):
        raise cki_api_error("claves y tipos no coinciden en table_schema de simple_dict", body)
    if len(set(names)) != len(names):
        raise cki_api_error("claves duplicadas en table_schema de simple_dict", body)
    return dict(zip(names, types))


def parse_scratchpad_schema(text, alias_type, body):
    if alias_type == "simple_dict":
        return parse_scratchpad_dict_schema(text, body)
    if alias_type != "simple_table":
        match = re.fullmatch(r"(-?\d+)h?", text)
        if not match:
            raise cki_api_error("table_schema q debe ser un código de tipo entero para alias no-tabla", body)
        return int(match.group(1))

    dictionary = split_q_top_level(text, "!", body)
    if len(dictionary) != 2:
        raise cki_api_error("table_schema q debe ser un diccionario", body)
    key_text, value_text = dictionary
    if key_text.startswith("(,") and key_text.endswith(")"):
        # q enlista clave y valor cuando la tabla tiene una sola columna.
        key_text = key_text[2:-1].strip()
        value_text = value_text[1:] if value_text.startswith(",") else value_text
    names = []
    position = 0
    while position < len(key_text):
        match = re.match(r"`([A-Za-z_][A-Za-z0-9_]*)", key_text[position:])
        if not match:
            raise cki_api_error("nombre de columna q no soportado en table_schema", body)
        names.append(match.group(1))
        position += match.end()

    if value_text.startswith("(") and value_text.endswith(")"):
        type_texts = split_q_top_level(value_text[1:-1], ";", body)
    else:
        type_texts = [value_text]
    types = []
    for item in type_texts:
        if not item.startswith(","):
            raise cki_api_error("tipo q inválido en table_schema", body)
        try:
            q_type = json.loads(item[1:].strip())
        except json.JSONDecodeError:
            raise cki_api_error("tipo q inválido en table_schema", body) from None
        if not isinstance(q_type, str) or len(q_type) != 1:
            raise cki_api_error("tipo q inválido en table_schema", body)
        types.append(q_type)
    if not names or len(names) != len(types):
        raise cki_api_error("columnas y tipos no coinciden en table_schema", body)
    if len(set(names)) != len(names):
        raise cki_api_error("nombres de columna duplicados en table_schema", body)
    return dict(zip(names, types))


def parse_scratchpad_triple(text, body):
    parts = [part.strip() for part in split_q_top_level(text, "\n", body) if part.strip()]
    if len(parts) != 3:
        raise cki_api_error("Scratchpad text no contiene exactamente el triple q", body)
    value, alias_text, schema_text = parts
    match = re.fullmatch(r"`([A-Za-z_][A-Za-z0-9_]*)", alias_text)
    if not match:
        raise cki_api_error("alias_type q inválido en Scratchpad text", body)
    alias_type = match.group(1)
    if alias_type not in {"atomic", "simple_list", "simple_dict", "simple_table", "semi_simple_dict", "function", "other"}:
        raise cki_api_error("alias_type no soportado en Scratchpad text", body)
    return value, alias_type, parse_scratchpad_schema(schema_text, alias_type, body)


def classification_envelope(response_body, source, output_format, csv_separator=None):
    api_response = response_value(response_body)
    if not isinstance(api_response, dict):
        raise cki_api_error("respuesta de ejecución inválida", response_body)
    result = response_payload(api_response, source)
    if source == "scratchpad":
        if not isinstance(result, str):
            raise cki_api_error("Scratchpad data debe ser texto q", response_body)
        value, alias_type, table_schema = parse_scratchpad_triple(result, response_body)
    else:
        if not isinstance(result, list) or len(result) != 3:
            raise cki_api_error("se esperaba el triple [query_result, alias_type, table_schema]", response_body)
        value, alias_type, table_schema = result

    if not isinstance(alias_type, str):
        raise cki_api_error("alias_type debe ser texto", response_body)
    if alias_type == "simple_table":
        if not isinstance(table_schema, dict) or not all(
            isinstance(name, str) and isinstance(q_type, str)
            for name, q_type in table_schema.items()
        ):
            raise cki_api_error("table_schema de simple_table debe ser un mapping de texto", response_body)
    elif alias_type == "simple_dict":
        if not isinstance(table_schema, dict) or not all(
            isinstance(name, str)
            and isinstance(q_type, int)
            and not isinstance(q_type, bool)
            for name, q_type in table_schema.items()
        ):
            raise cki_api_error("table_schema de simple_dict debe mapear cada entrada a un tipo q entero", response_body)
    elif isinstance(table_schema, bool) or not isinstance(table_schema, int):
        raise cki_api_error("table_schema de alias no-tabla debe ser un código de tipo q entero", response_body)

    envelope = {
        "source": source,
        "output_format": output_format,
        "stage": "execution",
        "success": True,
        "response": {
            "value": value,
            "alias_type": alias_type,
            "table_schema": table_schema,
        },
        "source_extra_info": source_extra_info(api_response, source, True),
        "error": None,
    }
    if csv_separator is not None:
        envelope["csv_separator"] = csv_separator
    return envelope


def render_with_ckidl(envelope):
    try:
        from ckidl import RenderError, render
    except ImportError as exc:
        raise CKIPresentationError("renderer_unavailable", "no se pudo importar ckidl") from exc
    try:
        rendered = render(envelope)
    except RenderError as exc:
        raise CKIPresentationError(exc.code, exc.message) from exc
    if not isinstance(rendered, str):
        raise CKIPresentationError("invalid_render", "ckidl.render debe devolver texto")
    return rendered


def write_presentation_error(source, output_format, extra_info, exc, csv_separator=None):
    write_envelope(
        source,
        "presentation",
        False,
        None,
        extra_info,
        {"kind": "presentation", "message": f"PRESENTATION: {exc.message}"},
        output_format,
        csv_separator,
    )


def source_extra_info(response, source, success):
    response = response if isinstance(response, dict) else {}
    if source == "qsql":
        header = response.get("header")
        header = header if isinstance(header, dict) else {}
        fields = ("auditID", "corr", "logCorr", "rcvTS", "http", "api")
        extra = {field: header.get(field) for field in fields}
        if not success:
            extra.update({field: header.get(field) for field in ("rc", "ac")})
        return extra

    memory = response.get("memory")
    memory = memory if isinstance(memory, dict) else {}
    extra = {
        "sessionID": response.get("sessionID"),
        "memory": {field: memory.get(field) for field in ("limit", "used", "heap")},
    }
    if not success:
        extra["stacktrace"] = ckipr.strip_marks_deep(response.get("stacktrace"))
    return extra


def api_error_message(diagnostic):
    if diagnostic in ("query failed", "q failed"):
        return "API: query failed"
    return f"API: (unexpected) {diagnostic}" if diagnostic else "API: respuesta inválida"


def error_value(exc, source):
    diagnostic = response_diagnostic(exc.response_body, source)
    if exc.kind == "http":
        message = str(exc)
        if diagnostic:
            message += f": {api_error_message(diagnostic)}"
    elif exc.kind == "timeout":
        message = str(exc)
    elif exc.kind == "transport":
        message = f"TRANSPORT: {exc}"
    elif exc.kind == "configuration":
        message = str(exc)
        if message.startswith("falta la variable de entorno "):
            message = "missing " + message.removeprefix("falta la variable de entorno ")
        message = f"CONFIGURATION: {message}"
    else:
        if diagnostic:
            message = api_error_message(diagnostic)
        elif exc.response_body and not isinstance(response_value(exc.response_body), str):
            message = f"API: (unexpected) {exc}"
        else:
            message = "API: respuesta inválida"
    return {"kind": exc.kind, "message": message}


def attach_backtrace(error_dict, mode, api_response, query_map=None):
    error = dict(error_dict)
    if not isinstance(api_response, dict):
        return error
    try:
        if not ckiopts.value("backtrace", os.environ):
            return error
        import ckibt

        if execution_succeeded(json.dumps(api_response), mode):
            # Classification/presentation failures over a successful execution have no q backtrace.
            return error
        if mode == "scratchpad":
            frames = ckibt.frames_from_scratchpad(api_response.get("stacktrace"))
            origin = "scratchpad_stacktrace"
        elif mode == "qsql":
            header = api_response.get("header")
            log_corr = header.get("logCorr") if isinstance(header, dict) else None
            if not isinstance(log_corr, str) or not log_corr:
                return error
            host = validate_host(os.environ.get("KX_HOST", "").strip())
            token = os.environ.get("KX_TOKEN", "").strip()
            if not token:
                return error
            entries = fetch_backtrace_log(host, token, log_corr)
            frames = ckibt.frames_from_dap_logs(entries)
            origin = "observe_logs"
        else:
            return error
        backtrace = ckibt.build_backtrace(frames, query_map, origin)
        if isinstance(backtrace, dict):
            error["backtrace"] = backtrace
    except Exception:
        # Diagnostics are best-effort: never replace the execution error.
        pass
    return error


def write_raw_response(response):
    sys.stdout.buffer.write(response)


def write_envelope(
    source, stage, success, response, extra_info, error=None, output_format=None, csv_separator=None
):
    envelope = {
        "source": source,
        **({"output_format": output_format} if output_format is not None else {}),
        **({"csv_separator": csv_separator} if csv_separator is not None else {}),
        "stage": stage,
        "success": success,
        "response": response,
        "source_extra_info": extra_info,
        "error": error,
    }
    stream = sys.stdout if success else sys.stderr
    if not success and output_format == "pretty":
        try:
            from ckidl import render_error

            rendered = render_error(envelope)
            if isinstance(rendered, str):
                stream.write(rendered)
                return
        except Exception:
            # Keep the error envelope available if pretty rendering itself fails.
            pass

    data = (json.dumps(envelope, separators=(",", ":")) + "\n").encode("ascii")
    stream_buffer = getattr(stream, "buffer", None)
    if stream_buffer is None:
        stream.write(data.decode("ascii"))
    else:
        stream_buffer.write(data)


def write_execution_error(
    source, response_body, error, output_format=None, csv_separator=None, query_map=None
):
    api_response = response_value(response_body)
    error = attach_backtrace(error, source, api_response, query_map)
    write_envelope(
        source,
        "execution",
        False,
        None,
        source_extra_info(api_response, source, False),
        error,
        output_format,
        csv_separator,
    )


def write_error_envelope(exc, source, output_format=None, csv_separator=None, query_map=None):
    if exc.stage == "execution" and exc.response_body is not None:
        write_execution_error(
            source,
            exc.response_body,
            error_value(exc, source),
            output_format,
            csv_separator,
            query_map,
        )
        return
    response = response_value(exc.response_body)
    write_envelope(
        source,
        exc.stage,
        False,
        None,
        source_extra_info(response, source, False),
        error_value(exc, source),
        output_format,
        csv_separator,
    )


def write_rendered_output(rendered, output_path=None):
    if output_path is None:
        sys.stdout.write(rendered)
        return
    directory = os.path.dirname(os.path.abspath(output_path))
    try:
        fd, temp_path = tempfile.mkstemp(prefix=f".{os.path.basename(output_path)}.", dir=directory)
    except OSError as exc:
        raise CKIPresentationError("output_error", f"no se pudo escribir {output_path!r}: {exc}") from exc
    try:
        with os.fdopen(fd, "w", encoding="utf-8", newline="") as output:
            fd = None
            output.write(rendered)
        os.replace(temp_path, output_path)
    except OSError as exc:
        if fd is not None:
            try:
                os.close(fd)
            except OSError:
                pass
        try:
            os.unlink(temp_path)
        except OSError:
            pass
        raise CKIPresentationError("output_error", f"no se pudo escribir {output_path!r}: {exc}") from exc


def main(argv=None):
    argv = list(sys.argv[1:] if argv is None else argv)
    available_command = argv[:2] == ["available", "daps"]
    if available_command:
        argv = argv[2:]

    parser = argparse.ArgumentParser(
        description=(
            "Ejecuta QSQL o q (Scratchpad por defecto; QSQL con KX_MODE=qsql) "
            "o lista DAPs con 'available daps'."
        )
    )
    ckiopts.add_arguments(parser, "ckite")
    parser.add_argument("query", nargs="?", help="QSQL o expresión q; si se omite, se lee de stdin")
    args = parser.parse_args(argv)
    if args.file is not None and args.query is not None:
        parser.error("--file no admite una query posicional")
    try:
        options = ckiopts.resolve(args, os.environ, available_command)
        file_path = ckiopts.value("file", os.environ, args) or args.query
    except ckiopts.OptionError as exc:
        parser.error(str(exc))
    mode = options["mode"]
    raw_output = options["raw"]
    file_mode = options["file_mode"]
    output_format = options["format"]
    csv_separator = options["csv_separator"]
    timeouts = (options["timeout"], options["client_timeout"])

    if available_command:
        if args.query is not None:
            parser.error("available daps no acepta una consulta")
        try:
            daps = run_available_daps(*timeouts)
        except CKIError as exc:
            write_error_envelope(exc, "qsql")
            return 1
        sys.stdout.write(json.dumps(daps, separators=(",", ":")) + "\n")
        return 0

    if file_mode:
        if not file_path:
            parser.error("Q_FILE=1 requiere la ruta del fichero como argumento posicional")
        try:
            query = read_query_file(file_path)
        except CKIError as exc:
            parser.error(str(exc))
    else:
        if args.query is None:
            if sys.stdin.isatty():
                parser.error("proporciona QSQL o una expresión q como argumento o por stdin")
            query = sys.stdin.read()
        else:
            query = args.query
        if not query.strip():
            parser.error("la consulta está vacía")

    execution_query = query
    query_map = None
    # KX_RAW=1 envía la query intacta, así que no admite marcadores.
    capture = PrintCapture() if options["prints"] and not raw_output else None
    if file_mode and capture is not None:
        execution_query, offset = ckipr.mark_file_query(query, capture.marks)
        query_map = file_query_map(execution_query, query, offset)
    elif file_mode:
        query_map = identity_query_map(query)
    elif not raw_output:
        try:
            execution_query, query_map = wrap_classification_query_mapped(
                query, marks=None if capture is None else capture.marks
            )
        except CKIError as exc:
            parser.error(str(exc))

    try:
        response = (
            run_scratchpad(
                execution_query,
                *timeouts,
                return_format="text",
            )
            if mode == "scratchpad"
            else run(
                execution_query,
                *timeouts,
                **({} if capture is None else {"on_dap": capture.set_dap}),
            )
        )
    except CKIError as exc:
        if exc.stage == "execution":
            write_prints(capture, mode, exc.response_body)
        if raw_output and exc.stage == "execution" and exc.response_body is not None:
            write_raw_response(exc.response_body)
        else:
            write_error_envelope(
                exc,
                mode,
                None if raw_output else output_format,
                None if raw_output else csv_separator,
                query_map,
            )
        return 1

    write_prints(capture, mode, response)
    succeeded = execution_succeeded(response, mode)
    if file_mode:
        if not succeeded:
            write_execution_error(
                "qsql",
                response,
                {"kind": "api", "message": api_error_message(response_diagnostic(response, "qsql"))},
                output_format,
                csv_separator,
                query_map,
            )
            return 1
        sys.stdout.write("Loaded\n")
        return 0
    if raw_output:
        write_raw_response(response)
        return 0 if succeeded else 1
    if not succeeded:
        write_execution_error(
            mode,
            response,
            {"kind": "api", "message": api_error_message(response_diagnostic(response, mode))},
            output_format,
            csv_separator,
            query_map,
        )
        return 1

    try:
        envelope = classification_envelope(response, mode, output_format, csv_separator)
    except CKIError as exc:
        write_error_envelope(exc, mode, output_format, csv_separator)
        return 1
    try:
        rendered = render_with_ckidl(envelope)
        write_rendered_output(rendered, options["output"])
    except CKIPresentationError as exc:
        write_presentation_error(
            mode,
            output_format,
            envelope["source_extra_info"],
            exc,
            csv_separator,
        )
        return 1
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
