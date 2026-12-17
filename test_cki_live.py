#!/usr/bin/env python3
"""Live validation of every option against KX Insights (read-only). See TESTING.md.

Uses the local KX Insights when it is running. DEV requires --profile dev --authorized-dev,
only after the user has authorized it. PROD is never accepted.
"""

import argparse
import json
import os
import subprocess
import sys
import tempfile
from pathlib import Path
from urllib.error import URLError
from urllib.request import urlopen

import ckiopts

ROOT = Path(__file__).resolve().parent
LOCAL_URL = "http://localhost:8089/realms/insights/.well-known/openid-configuration"
TABLE = "([] a:1 2; b:3 4)"
# query -> salida pretty, json y csv, igual en ambos modos.
SHAPES = {
    "([]a:`long$();b:`symbol$())": ("a | b\n--|--\n", [], "a,b\n"),
    "([]a:`long$())": ("a\n-\n", [], "a\n"),
    '0#([]s:("ab";"cd");t:2#.z.p)': ("s | t\n--|--\n", [], "s,t\n"),
    "([]a:1 2)": ("a\n-\n1\n2\n", [{"a": 1}, {"a": 2}], "a\n1\n2\n"),
    ".Q.dd": ("k){`/:x,`$$y}\n", "k){`/:x,`$$y}", "value\n\"k){`/:x,`$$y}\"\n"),
    r'value "{[a]\n  b:a; / ñ\n  b}"': (
        "{[a]\n  b:a; / ñ\n  b}\n", "{[a]\n  b:a; / ñ\n  b}", 'value\n"{[a]\n  b:a; / ñ\n  b}"\n',
    ),
}


class Failure(Exception):
    pass


def local_is_running():
    try:
        with urlopen(LOCAL_URL, timeout=5) as response:
            return response.status == 200
    except (URLError, OSError):
        return False


def execute(script, argv, env=None, stdin=""):
    """Run a CLI with only the option variables given here; proxies, credentials and profiles are inherited."""
    ours = {option.env for option in ckiopts.OPTIONS.values()} - {"CKIA_CREDENTIALS", "CKI_PROFILES", None}
    clean = {key: value for key, value in os.environ.items() if key not in ours}
    return subprocess.run(
        [sys.executable, str(ROOT / script), *argv],
        env={**clean, **(env or {})}, input=stdin, capture_output=True, text=True,
    )


class Target:
    def __init__(self, profile):
        self.profile = profile
        token = execute("ckia.py", ["token"], {"KX_PROFILE": profile})
        if token.returncode:
            raise Failure(
                f"{token.stderr.strip()}\nPide al usuario que se autentique: "
                f"KX_PROFILE={profile} python3 {ROOT / 'ckia.py'} login"
            )
        credentials = json.loads(token.stdout)
        self.direct = {"KX_HOST": credentials["host"], "KX_TOKEN": credentials["access_token"]}
        daps = json.loads(self.ok(self.cki(["available", "daps"])))
        dap = next((row for row in daps if row["instance"] == "hdb"), None)
        if dap is None:
            raise Failure("el entorno no publica ningún DAP hdb")
        self.qsql = {"KX_MODE": "qsql", "KX_ASSEMBLY": dap["assembly"], "KX_INSTANCE": "hdb"}

    def cki(self, argv, env=None, **kwargs):
        return execute("cki.py", argv, {"KX_PROFILE": self.profile, **(env or {})}, **kwargs)

    def ckite(self, argv, env=None, **kwargs):
        return execute("ckite.py", argv, {**self.direct, **(env or {})}, **kwargs)

    def ok(self, result, expected=None):
        if result.returncode or result.stderr:
            raise Failure(f"exit={result.returncode}; stderr={result.stderr.strip()[:600]}")
        if expected is not None and result.stdout != expected:
            raise Failure(f"se esperaba {expected!r}, se obtuvo {result.stdout[:600]!r}")
        return result.stdout

    def fails(self, result, text, code=1):
        if result.returncode != code or text not in result.stderr or result.stdout:
            raise Failure(
                f"se esperaba exit={code} con {text!r}; exit={result.returncode}; "
                f"stdout={result.stdout[:300]!r}; stderr={result.stderr.strip()[:600]}"
            )
        return result.stderr

    def every_source(self, name, text, env=None):
        """Yield a runner per way of setting the option: argument/variable, cki/ckite."""
        option = ckiopts.OPTIONS[name]
        env = {key: value for key, value in (env or {}).items() if key != option.env}
        for cli, run in (("cki", self.cki), ("ckite", self.ckite)):
            if option.env:
                yield lambda argv, run=run: run(argv, {**env, option.env: text})
            if cli in option.flag_in:
                flags = [f"{option.flag}={text}"]
                if option.switch:
                    flags = [option.flag if text == "1" else "--no-" + option.flag[2:]]
                yield lambda argv, run=run, flags=flags: run([*flags, *argv], env)


def check_mode(t):
    target = {key: value for key, value in t.qsql.items() if key != "KX_MODE"}
    for mode, marker in (("qsql", "header"), ("scratchpad", "sessionID")):
        for run in t.every_source("mode", mode, target):
            t.ok(run(["1+1"]), "2\n")
        for run in t.every_source("mode", mode, {**target, "KX_RAW": "1"}):
            if marker not in json.loads(t.ok(run(["1+1"]))):
                raise Failure(f"la respuesta raw no es de {mode}")


def check_profile(t):
    t.ok(execute("cki.py", ["--profile", t.profile, "1+1"]), "2\n")
    t.ok(execute("cki.py", ["--profile", t.profile, "1+1"], {"KX_PROFILE": "invalid"}), "2\n")
    t.ok(execute("cki.py", ["1+1"], {"KX_PROFILE": t.profile}), "2\n")


def check_assembly(t):
    for run in t.every_source("assembly", t.qsql["KX_ASSEMBLY"], t.qsql):
        t.ok(run(["1+1"]), "2\n")
    for run in t.every_source("assembly", "no-such-assembly", t.qsql):
        t.fails(run(["1+1"]), "no-such-assembly")


def check_instance(t):
    for run in t.every_source("instance", "hdb", t.qsql):
        t.ok(run(["1+1"]), "2\n")
    for run in t.every_source("instance", "no-such-instance", t.qsql):
        t.fails(run(["1+1"]), "no-such-instance")


def check_timeout(t):
    for env in ({}, t.qsql):
        for run in t.every_source("timeout", "20", env):
            t.ok(run(["1+1"]), "2\n")
        for run in t.every_source("timeout", "0", env):
            t.fails(run(["1+1"]), "mayor que cero", code=2)


def check_client_timeout(t):
    for env in ({}, t.qsql):
        for run in t.every_source("client_timeout", "20", env):
            t.ok(run(["1+1"]), "2\n")
        # Expires during discovery, before any query is sent.
        for run in t.every_source("client_timeout", "0.0001", env):
            t.fails(run(["1+1"]), "TIMEOUT: 0.0001s")


def check_format(t):
    for env in ({}, t.qsql):
        for run in t.every_source("format", "json", env):
            if json.loads(t.ok(run([TABLE]))) != [{"a": 1, "b": 3}, {"a": 2, "b": 4}]:
                raise Failure("JSON inesperado")
        for run in t.every_source("format", "csv", env):
            if t.ok(run([TABLE])).splitlines() != ["a,b", "1,3", "2,4"]:
                raise Failure("CSV inesperado")
        for run in t.every_source("format", "yaml", env):
            t.ok(run(["til 3"]), "- 0\n- 1\n- 2\n")
        for run in t.every_source("format", "pretty", env):
            t.ok(run(["1+1"]), "2\n")
        for query, (pretty, value, csv_text) in SHAPES.items():
            t.ok(t.cki(["--format", "pretty", query], env), pretty)
            t.ok(t.cki(["--format", "csv", query], env), csv_text)
            if json.loads(t.ok(t.cki(["--format", "json", query], env))) != value:
                raise Failure(f"JSON inesperado para {query!r}")


def check_csv_separator(t):
    for env in ({}, t.qsql):
        for separator in (";", "\t"):
            for run in t.every_source("csv_separator", separator, {**env, "KX_OUT_FORMAT": "csv"}):
                if t.ok(run([TABLE])).splitlines()[0] != f"a{separator}b":
                    raise Failure("separador CSV inesperado")


def check_raw(t):
    for env in ({}, t.qsql):
        for run in t.every_source("raw", "1", env):
            json.loads(t.ok(run(["1+1"])))
        for run in t.every_source("raw", "0", env):
            t.ok(run(["1+1"]), "2\n")


def check_backtrace(t):
    for env in ({}, t.qsql):
        for run in t.every_source("backtrace", "1", env):
            stderr = t.fails(run(["a+1"]), "Backtrace:\n")
            if ".ckidl_" in stderr:
                raise Failure("el backtrace contiene helpers cki")
        for run in t.every_source("backtrace", "0", env):
            if "Backtrace:" in t.fails(run(["a+1"]), "API:"):
                raise Failure("backtrace presente pese a estar desactivado")
        # Non-pretty errors keep the complete envelope.
        envelope = json.loads(t.fails(t.cki(["--format", "json", "a+1"], env), "{"))
        if envelope["success"] is not False or envelope["stage"] != "execution" or not envelope["error"]["backtrace"]["frames"]:
            raise Failure("envelope de error inesperado")


def check_prints(t):
    query = "show `antes; -1\"texto\"; 0N!`n; -2\"err\"; {show x; x} "
    printed = ["3", "`antes", "`n", "err", "texto"]
    with tempfile.TemporaryDirectory() as directory:
        path = Path(directory) / "query.q"
        path.write_text("/ nota\nshow `uno;\nf:{[x]\n  show x};\nf 3 / fin", encoding="utf-8")
        for value in ("", "1", "no"):
            for env in ({}, t.qsql):
                for run in t.every_source("prints", value, env):
                    result = run([query + "3"])
                    if (result.returncode, result.stdout, sorted(result.stderr.splitlines())) != (0, "3\n", printed):
                        raise Failure(f"prints inesperados: {result.stdout[:300]!r} {result.stderr[:600]!r}")
                    stderr = t.fails(run([query + "3; 1+`a; show `despues"]), "Backtrace:\n")
                    if not stderr.splitlines()[0] in printed or "CKI" in stderr or stderr.splitlines()[:5].count("3") != 1:
                        raise Failure(f"error con prints inesperado: {stderr[:600]!r}")
            for run in t.every_source("prints", value, t.qsql):
                result = run(["--file", str(path)])
                if (result.stdout, result.stderr) != ("Loaded\n", "`uno\n3\n"):
                    raise Failure(f"prints de fichero inesperados: {result.stdout!r} {result.stderr[:600]!r}")
        for env in ({}, t.qsql):
            for run in t.every_source("prints", "0", env):
                t.ok(run([query + "3"]), "3\n")
        for run in t.every_source("prints", "0", t.qsql):
            t.ok(run(["--file", str(path)]), "Loaded\n")
    # The envelope of non-pretty errors stays parseable as the last line, without marks.
    for env in ({}, t.qsql):
        stderr = t.fails(t.cki(["--format", "json", "show `antes; 1+`a"], env), "{")
        first, envelope = stderr.splitlines()
        if first != "`antes" or json.loads(envelope)["success"] is not False or "CKI" in stderr:
            raise Failure("envelope de error inesperado con prints")
        if "`antes" in t.ok(t.cki(["--raw", "show `antes; 1+1"], env)):
            raise Failure("raw no debe mostrar prints")


def check_file(t):
    with tempfile.TemporaryDirectory() as directory:
        path = Path(directory) / "query.q"
        path.write_text("1+1;\n2+2", encoding="utf-8")
        for run in t.every_source("file", str(path), {**t.qsql, "Q_FILE": "1"}):
            t.ok(run([]), "Loaded\n")


def check_q_file(t):
    with tempfile.TemporaryDirectory() as directory:
        path = Path(directory) / "query.q"
        path.write_text("1+1", encoding="utf-8")
        for run in t.every_source("q_file", "1", t.qsql):
            t.ok(run([str(path)]), "Loaded\n")
        t.ok(t.cki([str(path)], {**t.qsql, "Q_FILE": "0"}), "2\n")


def check_output(t):
    for env in ({}, t.qsql):
        with tempfile.TemporaryDirectory() as directory:
            path = Path(directory) / "out.csv"
            for run in t.every_source("output", str(path), {**env, "KX_OUT_FORMAT": "csv"}):
                path.unlink(missing_ok=True)
                t.ok(run([TABLE]), "")
                if path.read_text(encoding="utf-8").splitlines() != ["a,b", "1,3", "2,4"]:
                    raise Failure("fichero de salida inesperado")


def check_query(t):
    t.ok(t.cki([], {"KX_QUERY": "1+1"}, stdin="2+2"), "2\n")
    t.ok(t.cki(["2+2"], {"KX_QUERY": "1+1"}), "4\n")
    for run in (t.cki, t.ckite):
        t.ok(run([], stdin="1+1"), "2\n")


def check_host(t):
    t.ok(t.ckite(["1+1"]), "2\n")
    t.ok(t.cki(["1+1"], {"KX_HOST": "https://invalid.example"}), "2\n")
    t.fails(t.ckite(["1+1"], {"KX_HOST": ""}), "KX_HOST")


def check_token(t):
    t.ok(t.cki(["1+1"], {"KX_TOKEN": "invalid"}), "2\n")
    t.fails(t.ckite(["1+1"], {"KX_TOKEN": ""}), "KX_TOKEN")


def check_profiles(t):
    _, profiles = ckiopts.load_profiles(os.environ)
    profile = profiles[t.profile]
    entry = {"host": profile.host, "realm": profile.realm, "client_id": profile.client_id}
    with tempfile.TemporaryDirectory() as directory:
        path = Path(directory) / "profiles.json"
        path.write_text(json.dumps({"default": t.profile, "profiles": {t.profile: entry}}), encoding="utf-8")
        t.ok(execute("cki.py", ["1+1"], {"CKI_PROFILES": str(path)}), "2\n")
        missing = str(Path(directory) / "none.json")
        t.fails(execute("cki.py", ["1+1"], {"CKI_PROFILES": missing}), missing, code=2)


def check_credentials(t):
    with tempfile.TemporaryDirectory() as directory:
        missing = {"KX_PROFILE": t.profile, "CKIA_CREDENTIALS": str(Path(directory) / "none.json")}
        t.fails(execute("ckia.py", ["token"], missing), "LOGIN_REQUIRED")


# One entry per ckiopts.OPTIONS; test_ckiopts.py fails if any is missing.
CASES = {
    "mode": check_mode,
    "profile": check_profile,
    "assembly": check_assembly,
    "instance": check_instance,
    "timeout": check_timeout,
    "client_timeout": check_client_timeout,
    "format": check_format,
    "csv_separator": check_csv_separator,
    "raw": check_raw,
    "backtrace": check_backtrace,
    "prints": check_prints,
    "file": check_file,
    "output": check_output,
    "q_file": check_q_file,
    "query": check_query,
    "host": check_host,
    "token": check_token,
    "profiles": check_profiles,
    "credentials": check_credentials,
}


def select_profile(parser, args):
    try:
        _, profiles = ckiopts.load_profiles(os.environ)
    except ckiopts.OptionError as exc:
        parser.error(str(exc))
    if args.profile == "dev":
        if not args.authorized_dev:
            parser.error("DEV necesita la autorización del usuario; después, añade --authorized-dev")
        return "dev"
    if not local_is_running():
        parser.error(
            "no hay KX Insights local en http://localhost:8089. Pide autorización al usuario "
            "y usa --profile dev --authorized-dev"
        )
    if "local" not in profiles:
        parser.error("el fichero de perfiles no define local; añádelo (ver TESTING.md)")
    return "local"


def main(argv=None):
    parser = argparse.ArgumentParser(
        description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter
    )
    parser.add_argument("--profile", choices=("local", "dev"), default="local")
    parser.add_argument("--authorized-dev", action="store_true", help="el usuario ha autorizado usar DEV")
    parser.add_argument("--only", choices=CASES, action="append", help="limita las opciones comprobadas")
    args = parser.parse_args(argv)
    profile = select_profile(parser, args)

    try:
        target = Target(profile)
    except Failure as exc:
        print(f"live: {exc}", file=sys.stderr)
        return 1
    failed = 0
    for name in args.only or CASES:
        try:
            CASES[name](target)
        except Failure as exc:
            failed += 1
            print(f"FAIL {name}: {exc}", file=sys.stderr)
        else:
            print(f"ok   {name}", flush=True)
    print(f"{'FAIL' if failed else 'OK'}: perfil {profile}, {failed} opciones con fallos")
    return 1 if failed else 0


if __name__ == "__main__":
    raise SystemExit(main())
