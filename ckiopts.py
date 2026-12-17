"""Single definition of every cki/ckite/ckia option: argument, variable, default and validation.

Adding an option means adding it to OPTIONS plus its tests; see TESTING.md.
"""

import argparse
import json
import math
import re
from dataclasses import dataclass
from pathlib import Path
from typing import Any, Callable, Optional, Tuple
from urllib.parse import urlsplit

MODES = ("qsql", "scratchpad")
FORMATS = ("pretty", "csv", "json", "yaml")
DEFAULT_SERVER_TIMEOUT = 55.0
DEFAULT_CLIENT_ID = "insights-app"
LOOPBACK_HOSTS = ("localhost", "127.0.0.1", "::1")


class OptionError(ValueError):
    """Invalid option value or combination; CLIs report it as a usage error (exit code 2)."""


def _choice(choices):
    def parse(value):
        value = value.strip().lower()
        if value not in choices:
            raise OptionError(f"debe ser {', '.join(choices[:-1])} o {choices[-1]}")
        return value

    return parse


def _seconds(value):
    try:
        timeout = float(value)
    except ValueError:
        raise OptionError("debe ser un número de segundos") from None
    if not math.isfinite(timeout) or timeout <= 0:
        raise OptionError("debe ser un número finito mayor que cero")
    return timeout


def _switch(value):
    if value not in ("0", "1"):
        raise OptionError("debe ser 1 o 0")
    return value == "1"


def _unless_zero(value):
    """Only "0" turns it off; no value is an error (D-41 of cki-endpoint-resolution)."""
    return value != "0"


def _separator(value):
    if len(value) != 1 or value in '\r\n"':
        raise OptionError("debe ser un carácter distinto de CR, LF y comillas")
    return value


def _path(value):
    if not value:
        raise OptionError("requiere una ruta no vacía")
    return value


@dataclass(frozen=True)
class Option:
    name: str
    help: str
    flag: Optional[str] = None
    flag_in: Tuple[str, ...] = ()  # CLIs that expose the flag
    env: Optional[str] = None
    default: Any = None
    parse: Callable[[str], Any] = str.strip
    metavar: Optional[str] = None
    switch: bool = False  # --x / --no-x
    blank_is_value: bool = False  # " " and "\t" are values, not "unset"


_ALL = (
    Option("mode", "modo de ejecución", "--mode", ("cki",), "KX_MODE", "scratchpad",
           _choice(MODES), "{qsql,scratchpad}"),
    Option("profile", "perfil de autenticación", "--profile", ("cki",), "KX_PROFILE",
           metavar="NAME"),
    Option("assembly", "assembly para QSQL", "--assembly", ("cki",), "KX_ASSEMBLY"),
    Option("instance", "instancia para QSQL", "--instance", ("cki",), "KX_INSTANCE"),
    Option("timeout", "timeout de ejecución en servidor", "--timeout", ("cki", "ckite"),
           "KX_TIMEOUT", DEFAULT_SERVER_TIMEOUT, _seconds, "SECONDS"),
    Option("client_timeout", "timeout HTTP por petición; sin definir, el del servidor + 5s",
           "--client-timeout", ("cki", "ckite"), "KX_CLIENT_TIMEOUT", None, _seconds, "SECONDS"),
    Option("format", "formato de salida", "--format", ("cki", "ckite"), "KX_OUT_FORMAT", "pretty",
           _choice(FORMATS), "{" + ",".join(FORMATS) + "}"),
    Option("csv_separator", "separador CSV, un carácter", "--csv-separator", ("cki",),
           "KX_CSV_SEPARATOR", ",", _separator, "CHAR", blank_is_value=True),
    Option("raw", "devuelve el body de la API sin procesar", "--raw", ("cki",), "KX_RAW", False,
           _switch, switch=True),
    Option("backtrace", "añade el backtrace q a los errores", "--backtrace", ("cki",),
           "KX_BACKTRACE", True, _switch, switch=True),
    Option("file", "ejecuta el fichero como QSQL, sin clasificar", "--file", ("cki", "ckite"),
           metavar="PATH", parse=_path),
    Option("output", "fichero de salida (solo csv, json o yaml)", "--output", ("cki", "ckite"),
           metavar="PATH", parse=_path),
    # Variables without argument.
    Option("q_file", "la query posicional es la ruta de un fichero QSQL", env="Q_FILE",
           default=False, parse=_switch),
    Option("prints", "muestra lo que imprime la query; solo 0 lo desactiva", env="PRINTS",
           default=True, parse=_unless_zero),
    Option("query", "query o ruta de fichero (solo cki)", env="KX_QUERY"),
    Option("host", "origen HTTPS de KX; lo fija cki", env="KX_HOST"),
    Option("token", "access token; lo fija cki", env="KX_TOKEN"),
    Option("profiles", "ruta del fichero de perfiles (cki y ckia)", env="CKI_PROFILES"),
    Option("credentials", "ruta del almacén de credenciales (solo ckia)", env="CKIA_CREDENTIALS"),
)
OPTIONS = {option.name: option for option in _ALL}

# Configuration that cki hands to ckite through the environment. The query, --file and --output
# belong to a single invocation and travel as arguments or stdin.
FORWARDED = (
    "mode", "profile", "assembly", "instance", "timeout", "client_timeout", "format",
    "csv_separator", "raw", "backtrace", "prints",
)


@dataclass(frozen=True)
class Profile:
    name: str
    host: str
    realm: str
    client_id: str = DEFAULT_CLIENT_ID

    @property
    def issuer(self):
        return f"{self.host}/realms/{self.realm}"


def default_profiles_path(environ):
    config_home = environ.get("XDG_CONFIG_HOME") or Path.home() / ".config"
    return Path(config_home).expanduser() / "cki" / "profiles.json"


def parse_profile(name, data):
    if not re.fullmatch(r"[a-z0-9_-]+", name) or name == "default":
        raise OptionError("nombre no válido: usa minúsculas, números, - o _, y no 'default'")
    if not isinstance(data, dict):
        raise OptionError("debe ser un objeto con host y realm")
    unknown = set(data) - {"host", "realm", "client_id"}
    if unknown:
        raise OptionError(f"claves desconocidas: {', '.join(sorted(unknown))}")
    host, realm = data.get("host"), data.get("realm")
    client_id = data.get("client_id", DEFAULT_CLIENT_ID)
    try:
        parts = urlsplit(host if isinstance(host, str) else "")
        parts.port  # raises ValueError when invalid
    except ValueError:
        raise OptionError("host no es una URL válida") from None
    # Tokens travel to this host: plain HTTP is only acceptable without leaving the machine.
    secure = parts.scheme == "https" or (parts.scheme == "http" and parts.hostname in LOOPBACK_HOSTS)
    if (
        not secure or not parts.hostname or re.search(r"[\s?#@]", host)
        or parts.path not in ("", "/")
    ):
        raise OptionError("host debe ser un origen HTTPS sin ruta (HTTP solo en localhost)")
    if not isinstance(realm, str) or not re.fullmatch(r"[A-Za-z0-9._-]+", realm):
        raise OptionError("realm debe ser solo el nombre, por ejemplo insights")
    if not isinstance(client_id, str) or not client_id.strip():
        raise OptionError("client_id debe ser un texto no vacío")
    return Profile(name, host.rstrip("/"), realm, client_id)


def profiles_path(environ):
    override = value("profiles", environ)
    return Path(override).expanduser() if override else default_profiles_path(environ)


def load_profiles(environ):
    """Read the profiles file; return (default profile name, {name: Profile})."""
    path = profiles_path(environ)
    try:
        data = json.loads(path.read_text(encoding="utf-8"))
    except FileNotFoundError:
        raise OptionError(
            f"no existe el fichero de perfiles {path}; créalo con configure.py, "
            "en el repositorio de cki, o indica otra ruta con CKI_PROFILES"
        ) from None
    except OSError:
        raise OptionError(f"no se pudo leer el fichero de perfiles {path}") from None
    except ValueError:
        raise OptionError(f"el fichero de perfiles {path} no es JSON válido") from None
    entries = data.get("profiles") if isinstance(data, dict) else None
    if not isinstance(entries, dict) or not entries:
        raise OptionError(f"{path}: falta 'profiles', un objeto con al menos un perfil")
    profiles = {}
    for name, entry in entries.items():
        try:
            profiles[name] = parse_profile(name, entry)
        except OptionError as exc:
            raise OptionError(f"{path}: perfil {name!r}: {exc}") from None
    default = data.get("default")
    if not isinstance(default, str) or default not in profiles:
        raise OptionError(f"{path}: 'default' debe ser uno de los perfiles definidos")
    return default, profiles


def _profile_name(raw, default, profiles):
    name = raw.strip().lower()
    if name == "default":
        return default
    if name not in profiles:
        raise OptionError(f"debe ser uno de: {', '.join((*profiles, 'default'))}")
    return name


def add_arguments(parser, cli):
    for option in _ALL:
        if cli not in option.flag_in:
            continue
        help_text = option.help
        if option.env:
            help_text += f" ({option.env})"
        if option.switch:
            parser.add_argument(
                option.flag, dest=option.name, action=argparse.BooleanOptionalAction, help=help_text
            )
        else:
            parser.add_argument(
                option.flag, dest=option.name, metavar=option.metavar, help=help_text
            )


def given(args, name):
    """Whether the user passed this option as an argument."""
    return getattr(args, name, None) is not None


def value(name, environ, args=None, default=None):
    """Resolve one option: argument > variable > default. An empty variable counts as unset."""
    option = OPTIONS[name]
    source = option.flag
    raw = getattr(args, name, None)
    if raw is None and option.env:
        source = option.env
        raw = environ.get(option.env)
        if raw is not None and not (raw if option.blank_is_value else raw.strip()):
            raw = None
    parse = option.parse
    if name == "profile":  # valid values and default come from the profiles file
        default, profiles = load_profiles(environ)
        parse = lambda text: _profile_name(text, default, profiles)
    if raw is None:
        return option.default if default is None else default
    if isinstance(raw, bool):
        return raw
    try:
        return parse(raw)
    except OptionError as exc:
        raise OptionError(f"{source} {exc}") from None


def resolve(args, environ, available=False, default_mode=None):
    """Resolve and cross-check the options shared by cki and ckite.

    A variable that does not apply is ignored; an argument that does not apply is an error.
    Options that do not apply to the invocation are None in the result.
    """
    def get(name, default=None):
        return value(name, environ, args, default)

    options = dict.fromkeys(("format", "csv_separator", "output"))
    options.update(raw=False, backtrace=True, prints=True)
    options["mode"] = get("mode", default_mode)
    options["timeout"] = get("timeout")
    options["client_timeout"] = get("client_timeout")
    options["file_mode"] = given(args, "file") or get("q_file")

    if available:
        if options["file_mode"]:
            raise OptionError("available daps no admite --file ni Q_FILE=1")
        for name in ("output", "format", "csv_separator"):
            if given(args, name):
                raise OptionError(f"available daps no admite {OPTIONS[name].flag}")
        if getattr(args, "raw", None):
            raise OptionError("available daps no admite --raw")
        if options["mode"] != "qsql":
            raise OptionError("available daps requiere el modo qsql (KX_MODE=qsql)")
        return options

    options["raw"] = get("raw")
    options["backtrace"] = get("backtrace")
    options["prints"] = get("prints")
    options["output"] = get("output")
    if options["file_mode"]:
        if options["mode"] != "qsql":
            raise OptionError("--file/Q_FILE=1 requiere el modo qsql; no se ejecutará como Scratchpad")
        if options["raw"]:
            raise OptionError("--file/Q_FILE=1 no admite KX_RAW=1/--raw")
        if options["output"] is not None:
            raise OptionError("--file/Q_FILE=1 no admite --output")
    if options["raw"]:
        for name in ("output", "format", "csv_separator"):
            if given(args, name):
                raise OptionError(f"KX_RAW=1/--raw no admite {OPTIONS[name].flag}")
        return options

    options["format"] = get("format")
    if options["file_mode"] and options["format"] != "pretty":
        raise OptionError("--file/Q_FILE=1 solo admite el formato pretty")
    if options["output"] is not None and options["format"] == "pretty":
        raise OptionError("--output requiere el formato csv, json o yaml (--format/KX_OUT_FORMAT)")
    if options["format"] == "csv":
        options["csv_separator"] = get("csv_separator")
    elif given(args, "csv_separator"):
        raise OptionError("--csv-separator requiere el formato csv (--format/KX_OUT_FORMAT)")
    return options


def to_environment(options):
    """Variables ckite needs to see; None means the variable must be removed."""
    variables = {}
    for name in FORWARDED:
        resolved = options.get(name)
        if isinstance(resolved, bool):
            resolved = "1" if resolved else "0"
        variables[OPTIONS[name].env] = None if resolved in (None, "") else str(resolved)
    return variables
