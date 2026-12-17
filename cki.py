#!/usr/bin/env python3
"""CLI that combines ckia authentication with ckite query execution."""

import argparse
import json
import os
import subprocess
import sys
from pathlib import Path

import ckiopts

AUTH_CLI = Path(__file__).resolve().with_name("ckia.py")
ENDPOINT_CLI = Path(__file__).resolve().with_name("ckite.py")


def read_query(value, parser):
    path = Path(value).expanduser()
    try:
        if path.is_file():
            value = path.read_text(encoding="utf-8")
    except (OSError, UnicodeError):
        parser.error(f"no se pudo leer el archivo de query: {path}")
    if not value.strip():
        parser.error("la query está vacía")
    return value


def get_credentials(profile):
    env = os.environ.copy()
    env["KX_PROFILE"] = profile
    token_command = [sys.executable, str(AUTH_CLI), "token"]
    try:
        result = subprocess.run(token_command, env=env, capture_output=True, check=False)
        if result.returncode and result.stderr.startswith(b"LOGIN_REQUIRED:"):
            try:
                terminal = open("/dev/tty")
            except OSError:
                terminal = None
            if terminal is not None:
                with terminal:
                    login = subprocess.run(
                        [sys.executable, str(AUTH_CLI), "login"],
                        env=env,
                        stdin=terminal,
                        check=False,
                    )
                if login.returncode:
                    return login.returncode, None
                result = subprocess.run(
                    token_command, env=env, capture_output=True, check=False
                )
    except OSError:
        print("cki: no se pudo ejecutar ckia.py en esta instalación", file=sys.stderr)
        return 1, None
    if result.returncode:
        sys.stderr.write(result.stderr.decode("utf-8", "replace"))
        return result.returncode, None
    try:
        credentials = json.loads(result.stdout)
    except (json.JSONDecodeError, UnicodeDecodeError):
        print("cki: respuesta JSON inválida de ckia", file=sys.stderr)
        return 1, None
    if (
        not isinstance(credentials, dict)
        or not isinstance(credentials.get("host"), str)
        or not credentials["host"].strip()
        or not isinstance(credentials.get("access_token"), str)
        or not credentials["access_token"].strip()
    ):
        print("cki: ckia no devolvió host y access_token válidos", file=sys.stderr)
        return 1, None
    return 0, credentials


def run_endpoint(options, endpoint_args, query):
    code, credentials = get_credentials(options["profile"])
    if code:
        return code

    env = os.environ.copy()
    forwarded = ckiopts.to_environment(options)
    forwarded.update(
        KX_HOST=credentials["host"], KX_TOKEN=credentials["access_token"], KX_QUERY=None, Q_FILE=None
    )
    for name, value in forwarded.items():
        if value is None:
            env.pop(name, None)
        else:
            env[name] = value

    command = [sys.executable, str(ENDPOINT_CLI), *endpoint_args]
    try:
        kwargs = {"env": env, "check": False}
        if query is not None:
            kwargs.update(input=query, text=True, encoding="utf-8")
        return subprocess.run(command, **kwargs).returncode
    except OSError:
        print("cki: no se pudo ejecutar ckite.py en esta instalación", file=sys.stderr)
        return 1


def main(argv=None):
    parser = argparse.ArgumentParser(
        prog="cki",
        description="Envía queries a KX con autenticación por perfil; Scratchpad es el modo predeterminado.",
        epilog="Los argumentos prevalecen sobre las variables de entorno indicadas entre paréntesis.",
    )
    ckiopts.add_arguments(parser, "cki")
    parser.add_argument("items", nargs="*", help="query, archivo de query o 'available daps'")
    args = parser.parse_intermixed_args(argv)

    available = args.items == ["available", "daps"]
    if args.items and not available and len(args.items) != 1:
        parser.error("indica una query, un archivo o el comando 'available daps'")
    if args.file is not None and args.items:
        parser.error("--file no admite una query posicional")

    # Everything is validated here, before authentication.
    try:
        options = ckiopts.resolve(
            args, os.environ, available, default_mode="qsql" if available else None
        )
        for name in ("profile", "assembly", "instance"):
            options[name] = ckiopts.value(name, os.environ, args)
        env_query = ckiopts.value("query", os.environ)
        file_path = ckiopts.value("file", os.environ, args)
    except ckiopts.OptionError as exc:
        parser.error(str(exc))

    if available:
        if env_query:
            parser.error("available daps no acepta KX_QUERY")
        return run_endpoint(options, ["available", "daps"], None)
    if options["mode"] == "qsql" and not (options["assembly"] and options["instance"]):
        parser.error("QSQL requiere --assembly/KX_ASSEMBLY y --instance/KX_INSTANCE")

    if options["file_mode"]:
        file_path = file_path or (args.items[0] if args.items else env_query)
        if not file_path:
            parser.error("Q_FILE=1 requiere una ruta en el argumento posicional o KX_QUERY")
        return run_endpoint(options, ["--file", file_path], None)

    if args.items:
        query = read_query(args.items[0], parser)
    elif env_query:
        query = read_query(os.environ["KX_QUERY"], parser)
    elif not sys.stdin.isatty():
        try:
            query = sys.stdin.read()
        except OSError:
            parser.error("no se pudo leer la query de stdin")
        if not query.strip():
            parser.error("la query está vacía")
    else:
        parser.error("proporciona una query como argumento, con KX_QUERY o por stdin")

    output_args = [] if options["output"] is None else ["--output", options["output"]]
    return run_endpoint(options, output_args, query)


if __name__ == "__main__":
    raise SystemExit(main())
