#!/usr/bin/env python3
"""Offline option tests. Every entry in ckiopts.OPTIONS needs a CASES entry; see TESTING.md."""

import argparse
import io
import itertools
import json
import os
import re
import tempfile
import unittest
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import patch

import cki
import ckia
import ckiopts
import ckite
import test_cki_live

ROOT = Path(__file__).resolve().parent
QSQL = {"KX_MODE": "qsql", "KX_ASSEMBLY": "env-asm", "KX_INSTANCE": "hdb"}
REAL_DEFAULT_PATH = ckiopts.default_profiles_path
EXAMPLE_PROFILES = ROOT / "profiles.example.json"


def setUpModule():
    """Never read the real profiles file of the machine."""
    patcher = patch("ckiopts.default_profiles_path", return_value=EXAMPLE_PROFILES)
    patcher.start()
    unittest.addModuleCleanup(patcher.stop)


class Case:
    """valid: (text, parsed value) pairs, at least two and none equal to the default."""

    def __init__(self, default, valid, invalid=(), context=None):
        self.default, self.valid, self.invalid = default, valid, invalid
        self.context = context or {}  # variables that make the option applicable


TEXT = (("one", "one"), (" two ", "two"))
SECONDS = dict(
    valid=(("12.5", 12.5), (" 7 ", 7.0), ("1e2", 100.0)),
    invalid=("0", "-1", "nan", "inf", "bad", "5s"),
)
SWITCH_INVALID = ("true", "yes", "2", " 1", "01")
CASES = {
    "mode": Case("scratchpad", (("qsql", "qsql"), (" QSQL ", "qsql"), ("Scratchpad", "scratchpad")),
                 ("local", "sql"), {"KX_ASSEMBLY": "a", "KX_INSTANCE": "i"}),
    "profile": Case("dev", (("prod", "prod"), (" PROD ", "prod"), ("dev", "dev"), ("default", "dev")),
                    ("nope", "production")),
    "assembly": Case(None, TEXT, context=QSQL),
    "instance": Case(None, TEXT, context=QSQL),
    "timeout": Case(55.0, **SECONDS),
    "client_timeout": Case(None, **SECONDS),
    "format": Case("pretty", (("json", "json"), (" CSV ", "csv"), ("yaml", "yaml"), ("pretty", "pretty")),
                   ("xml", "raw", "common")),
    "csv_separator": Case(",", ((";", ";"), ("\t", "\t"), (" ", " ")), ("ab", "\n", "\r", '"'),
                          {"KX_OUT_FORMAT": "csv"}),
    "raw": Case(False, (("1", True), ("0", False)), SWITCH_INVALID),
    "backtrace": Case(True, (("0", False), ("1", True)), SWITCH_INVALID),
    "file": Case(None, (("a.q", "a.q"), ("dir/b.q", "dir/b.q")), ("",), QSQL),
    "output": Case(None, (("a.csv", "a.csv"), ("dir/b.csv", "dir/b.csv")), ("",), {"KX_OUT_FORMAT": "csv"}),
    "q_file": Case(False, (("1", True), ("0", False)), SWITCH_INVALID, QSQL),
    "prints": Case(True, (("0", False), ("1", True), ("no", True), (" 0", True), ("00", True))),
    "query": Case(None, TEXT),
    "host": Case(None, TEXT),
    "token": Case(None, TEXT),
    "profiles": Case(None, TEXT),
    "credentials": Case(None, TEXT),
}


def flag_tokens(option, text):
    if option.switch:
        return [option.flag if text == "1" else "--no-" + option.flag[2:]]
    return [f"{option.flag}={text}"]


def parse_flags(option, cli, text):
    parser = argparse.ArgumentParser()
    ckiopts.add_arguments(parser, cli)
    return parser.parse_args(flag_tokens(option, text))


class RegistryGuards(unittest.TestCase):
    """Fail when an option is added without definition, tests or documentation."""

    def test_every_option_has_offline_cases(self):
        self.assertEqual(set(CASES), set(ckiopts.OPTIONS))
        for name, case in CASES.items():
            with self.subTest(option=name):
                self.assertGreaterEqual(len(case.valid), 2)
                self.assertTrue(any(parsed != case.default for _, parsed in case.valid))

    def test_every_option_has_live_case(self):
        self.assertEqual(set(test_cki_live.CASES), set(ckiopts.OPTIONS))

    def test_options_are_only_defined_in_the_registry(self):
        known = {option.env for option in ckiopts.OPTIONS.values() if option.env}
        for module in (cki, ckia, ckite):
            source = Path(module.__file__).read_text(encoding="utf-8")
            with self.subTest(module=module.__name__):
                used = set(re.findall(r"\b(?:KX_[A-Z_]+|CKIA_[A-Z]+|CKI_[A-Z]+|Q_FILE|PRINTS)\b", source))
                self.assertLessEqual(used, known)
                self.assertNotRegex(source, r"add_argument\(\s*[\"']-", "flag fuera de ckiopts")

    def test_each_cli_exposes_exactly_its_flags(self):
        for cli, module in (("cki", cki), ("ckite", ckite)):
            stdout = io.StringIO()
            with self.subTest(cli=cli), patch("sys.stdout", stdout):
                with self.assertRaises(SystemExit) as raised:
                    module.main(["--help"])
                self.assertEqual(raised.exception.code, 0)
                expected = {"--help"}
                for option in ckiopts.OPTIONS.values():
                    if cli in option.flag_in:
                        expected.add(option.flag)
                        if option.switch:
                            expected.add("--no-" + option.flag[2:])
                options = stdout.getvalue().split("options:")[-1]
                self.assertEqual(
                    set(re.findall(r"(?<![\w-])--[a-z][a-z-]*", options)), expected
                )

    def test_every_option_is_documented_in_the_readme_table(self):
        rows = [line for line in (ROOT / "README.md").read_text(encoding="utf-8").splitlines()
                if line.startswith("|")]
        for option in ckiopts.OPTIONS.values():
            for text in filter(None, (option.flag, option.env)):
                with self.subTest(option=option.name, text=text):
                    self.assertTrue(any(f"`{text}" in row for row in rows))


class ProfilesFileTests(unittest.TestCase):
    DEV = {"host": "https://kx.example.com", "realm": "insights"}

    def load(self, content):
        with tempfile.TemporaryDirectory() as directory:
            path = Path(directory) / "profiles.json"
            path.write_text(content if isinstance(content, str) else json.dumps(content), encoding="utf-8")
            return ckiopts.load_profiles({"CKI_PROFILES": str(path)})

    def test_valid_file(self):
        default, profiles = self.load({"default": "local", "profiles": {
            "dev": {**self.DEV, "host": "https://kx.example.com:8443/", "client_id": "other"},
            "local": {"host": "http://localhost:8089", "realm": "insights"},
        }})
        self.assertEqual(default, "local")
        self.assertEqual(profiles["dev"], ckiopts.Profile("dev", "https://kx.example.com:8443", "insights", "other"))
        self.assertEqual(profiles["local"].client_id, ckiopts.DEFAULT_CLIENT_ID)
        self.assertEqual(profiles["local"].issuer, "http://localhost:8089/realms/insights")

    def test_default_comes_from_the_file(self):
        with tempfile.TemporaryDirectory() as directory:
            path = Path(directory) / "profiles.json"
            path.write_text(json.dumps({"default": "pre", "profiles": {"dev": self.DEV, "pre": self.DEV}}))
            env = {"CKI_PROFILES": str(path)}
            self.assertEqual(ckiopts.value("profile", env), "pre")
            self.assertEqual(ckiopts.value("profile", {**env, "KX_PROFILE": "default"}), "pre")
            self.assertEqual(ckiopts.value("profile", {**env, "KX_PROFILE": "dev"}), "dev")
            with self.assertRaisesRegex(ckiopts.OptionError, "dev, pre, default"):
                ckiopts.value("profile", {**env, "KX_PROFILE": "prod"})

    def test_invalid_files(self):
        def one(**changes):
            return {"default": "dev", "profiles": {"dev": {**self.DEV, **changes}}}

        cases = [
            ("{", "JSON"),
            ("[]", "profiles"),
            ({"default": "dev"}, "profiles"),
            ({"default": "dev", "profiles": {}}, "profiles"),
            ({"profiles": {"dev": self.DEV}}, "'default'"),
            ({"default": "prod", "profiles": {"dev": self.DEV}}, "'default'"),
            ({"default": ["dev"], "profiles": {"dev": self.DEV}}, "'default'"),
            ({"default": "dev", "profiles": {"dev": "x"}}, "objeto"),
            (one(hots="x"), "hots"),
            (one(client_id=" "), "client_id"),
            (one(client_id=1), "client_id"),
        ]
        cases += [({"default": name, "profiles": {name: self.DEV}}, "nombre") for name in ("default", "Dev", "a b", "")]
        cases += [(one(realm=realm), "realm") for realm in (None, "", "/realms/insights", "a?b", 1)]
        cases += [(one(host=host), "host") for host in (
            None, "", 1, "kx.example.com", "http://kx.example.com", "ftp://localhost", "https://",
            "http://localhost.example.com", "https://u@kx.example.com", "https://kx.example.com/path",
            "https://kx.example.com?a=1", "https://kx.example.com#a", "https://kx.example.com:bad",
            "https://kx.example.com\n")]
        for content, message in cases:
            with self.subTest(content=content), self.assertRaisesRegex(ckiopts.OptionError, message):
                self.load(content)

    def test_missing_file_names_the_path_and_not_the_profile_variable(self):
        env = {"CKI_PROFILES": "/nonexistent/p.json", "KX_PROFILE": "dev"}
        with self.assertRaisesRegex(ckiopts.OptionError, "^no existe .*/nonexistent/p.json.*CKI_PROFILES"):
            ckiopts.value("profile", env)

    def test_default_path(self):
        self.assertEqual(REAL_DEFAULT_PATH({"XDG_CONFIG_HOME": "/x"}), Path("/x/cki/profiles.json"))
        with patch.object(Path, "home", return_value=Path("/home/u")):
            self.assertEqual(REAL_DEFAULT_PATH({}), Path("/home/u/.config/cki/profiles.json"))


class ResolutionTests(unittest.TestCase):
    """argument > variable > default, and the same validation for both sources."""

    def options(self, with_flag=False, with_env=False):
        for name, case in CASES.items():
            option = ckiopts.OPTIONS[name]
            if (with_flag and not option.flag) or (with_env and not option.env):
                continue
            yield option, case

    def test_default(self):
        for option, case in self.options():
            with self.subTest(option=option.name):
                self.assertEqual(ckiopts.value(option.name, {}), case.default)

    def test_empty_variable_is_unset(self):
        for option, case in self.options(with_env=True):
            for blank in ("",) if option.blank_is_value else ("", "  "):
                with self.subTest(option=option.name, blank=blank):
                    self.assertEqual(ckiopts.value(option.name, {option.env: blank}), case.default)

    def test_variable(self):
        for option, case in self.options(with_env=True):
            for text, parsed in case.valid:
                with self.subTest(option=option.name, text=text):
                    self.assertEqual(ckiopts.value(option.name, {option.env: text}), parsed)
            for text in case.invalid:
                with self.subTest(option=option.name, invalid=text):
                    with self.assertRaisesRegex(ckiopts.OptionError, f"^{option.env} "):
                        ckiopts.value(option.name, {option.env: text})

    def test_argument(self):
        for option, case in self.options(with_flag=True):
            for cli in option.flag_in:
                for text, parsed in case.valid:
                    with self.subTest(option=option.name, cli=cli, text=text):
                        args = parse_flags(option, cli, text)
                        self.assertEqual(ckiopts.value(option.name, {}, args), parsed)
                for text in () if option.switch else case.invalid:
                    with self.subTest(option=option.name, cli=cli, invalid=text):
                        with self.assertRaisesRegex(ckiopts.OptionError, f"^{option.flag} "):
                            ckiopts.value(option.name, {}, parse_flags(option, cli, text))

    def test_argument_wins_over_valid_and_invalid_variable(self):
        for option, case in self.options(with_flag=True, with_env=True):
            for (text, parsed), (other, _) in itertools.permutations(case.valid, 2):
                for env_text in (other, *case.invalid):
                    with self.subTest(option=option.name, flag=text, env=env_text):
                        args = parse_flags(option, option.flag_in[0], text)
                        self.assertEqual(
                            ckiopts.value(option.name, {option.env: env_text}, args), parsed
                        )

    def test_forwarded_configuration_round_trips(self):
        for name in ckiopts.FORWARDED:
            option = ckiopts.OPTIONS[name]
            for _, parsed in CASES[name].valid:
                with self.subTest(option=name, value=parsed):
                    env = ckiopts.to_environment({name: parsed})
                    self.assertEqual(ckiopts.value(name, {option.env: env[option.env]}), parsed)


class ChainHarness(unittest.TestCase):
    """Runs the real cki -> ckite hand-off in process; only authentication and HTTP are faked."""

    def invoke(self, argv, env=None, cli="cki", fail=False, stdin=""):
        seen = SimpleNamespace(auth=[], child=None, call=None, logs=0, prints=0, code=None, out="", err="")
        header = {"rc": 10, "ai": "boom", "logCorr": "corr"} if fail else {"rc": 0}
        table = [[{"c1": 1, "c2": 2}], "simple_table", {"c1": "j", "c2": "j"}]
        qsql = json.dumps({"header": header, "payload": [] if fail else table}).encode()
        scratchpad = json.dumps(
            {"error": True, "errorMsg": "boom", "data": "", "stacktrace": []} if fail
            else {"error": False, "data": "1 2\n`simple_list\n7h\n", "sessionID": "s"}).encode()

        def record(mode, response):
            def call(query, server_timeout, client_timeout, **_):
                seen.call = SimpleNamespace(
                    mode=mode, query=query, timeout=server_timeout, client_timeout=client_timeout,
                    env=dict(os.environ))
                return response
            return call

        def daps(server_timeout, client_timeout):
            seen.call = SimpleNamespace(
                mode="daps", timeout=server_timeout, client_timeout=client_timeout, env=dict(os.environ))
            return []

        def logs(*_):
            seen.logs += 1
            return []

        def prints(*_):
            seen.prints += 1
            return ["printed"]

        def process(command, **kwargs):
            if command[1] == str(cki.AUTH_CLI):
                seen.auth.append(kwargs["env"]["KX_PROFILE"])
                token = {"host": "https://kx.example", "access_token": "t"}
                return SimpleNamespace(returncode=0, stdout=json.dumps(token).encode(), stderr=b"")
            seen.child = SimpleNamespace(argv=command[2:], env=kwargs["env"])
            with patch.dict(os.environ, kwargs["env"], clear=True), patch(
                "sys.stdin", io.StringIO(kwargs.get("input", ""))
            ):
                return SimpleNamespace(returncode=ckite.main(command[2:]))

        out, err = io.TextIOWrapper(io.BytesIO(), "utf-8"), io.TextIOWrapper(io.BytesIO(), "utf-8")
        credentials = {"KX_HOST": "https://kx.example", "KX_TOKEN": "t"} if cli == "ckite" else {}
        with patch.dict(os.environ, {**credentials, **(env or {})}, clear=True), patch(
            "cki.subprocess.run", side_effect=process
        ), patch("ckite.run", record("qsql", qsql)), patch(
            "ckite.run_scratchpad", record("scratchpad", scratchpad)
        ), patch("ckite.run_available_daps", daps), patch(
            "ckite.fetch_backtrace_log", logs
        ), patch("ckite.PrintCapture.fetch", prints), patch("sys.stdout", out), patch("sys.stderr", err), patch("sys.stdin", io.StringIO(stdin)):
            try:
                seen.code = {"cki": cki, "ckite": ckite}[cli].main(argv)
            except SystemExit as exc:
                seen.code = exc.code
            for stream in (out, err):
                stream.flush()
        seen.out, seen.err = (stream.buffer.getvalue().decode() for stream in (out, err))
        return seen

    def assert_usage_error(self, seen, message=None):
        self.assertEqual(seen.code, 2, seen.err)
        self.assertEqual(seen.auth, [], "debe fallar antes de autenticarse")
        self.assertIsNone(seen.call)
        if message:
            self.assertIn(message, seen.err)


class EffectTests(ChainHarness):
    """Each option changes what finally reaches KX, stdout or disk, from argument and variable."""

    def sources(self, name, text, context):
        """Yield (label, cli, argv, env) for each way of setting an option."""
        option = ckiopts.OPTIONS[name]
        context = {key: val for key, val in context.items() if key != option.env}
        if option.env:
            for cli in ("cki", "ckite"):
                yield f"{cli} env", cli, [], {**context, option.env: text}
        for cli in option.flag_in:
            yield f"{cli} flag", cli, flag_tokens(option, text), context

    def check(self, name, text, context, observe, expected, skip_cli=None, argv=("1+1",), **kwargs):
        for label, cli, flags, env in self.sources(name, text, context):
            if cli == skip_cli:
                continue
            with self.subTest(option=name, source=label, text=text):
                seen = self.invoke([*flags, *argv], env, cli, **kwargs)
                self.assertEqual(observe(seen), expected, seen.err)

    def test_mode(self):
        for text, parsed in CASES["mode"].valid:
            self.check("mode", text, CASES["mode"].context, lambda s: s.call.mode, parsed)

    def test_profile(self):
        for text, parsed in CASES["profile"].valid:
            self.check("profile", text, {}, lambda s: s.auth, [parsed], skip_cli="ckite")
            with patch.dict(os.environ, {"KX_PROFILE": text}, clear=True):
                self.assertEqual(ckia.selected_profile().name, parsed)

    def test_assembly_and_instance(self):
        for name in ("assembly", "instance"):
            env_name = ckiopts.OPTIONS[name].env
            for text, parsed in CASES[name].valid:
                self.check(name, text, QSQL, lambda s: s.call.env[env_name].strip(), parsed)
            self.assert_usage_error(
                self.invoke(["1+1"], {k: v for k, v in QSQL.items() if k != env_name}), env_name)

    def test_timeouts_in_every_mode(self):
        for context, argv in (({}, ["1+1"]), (QSQL, ["1+1"]), ({"KX_MODE": "qsql"}, ["available", "daps"])):
            for name in ("timeout", "client_timeout"):
                for text, parsed in CASES[name].valid:
                    for label, cli, flags, env in self.sources(name, text, context):
                        with self.subTest(source=label, argv=argv, text=text):
                            seen = self.invoke([*argv, *flags], env, cli)
                            self.assertEqual(seen.code, 0, seen.err)
                            self.assertEqual(getattr(seen.call, name), parsed)

    def test_format_and_separator(self):
        rendered = {
            "pretty": lambda out: "c1" in out and "," not in out,
            "json": lambda out: json.loads(out) == [{"c1": 1, "c2": 2}],
            "csv": lambda out: out.splitlines() == ["c1,c2", "1,2"],
        }
        for text, matches in rendered.items():
            self.check("format", text, QSQL, lambda s: (s.code, matches(s.out)), (0, True))
        for label, cli, flags, env in self.sources("format", "yaml", {}):
            with self.subTest(source=label):
                self.assertEqual(self.invoke([*flags, "1 2"], env, cli).out, "- 1\n- 2\n")
        for text, parsed in CASES["csv_separator"].valid:
            self.check("csv_separator", text, {**QSQL, "KX_OUT_FORMAT": "csv"},
                       lambda s: s.out.splitlines(), [f"c1{parsed}c2", f"1{parsed}2"])

    def test_raw(self):
        for context in ({}, QSQL):
            key = "payload" if context else "sessionID"
            self.check("raw", "1", context, lambda s: key in json.loads(s.out), True)
            self.check("raw", "1", context, lambda s: s.call.query, "1+1")
            self.check("raw", "0", context, lambda s: s.out.startswith("{"), False)
        seen = self.invoke(["--no-raw", "--format", "json", "1+1"], {"KX_RAW": "1"})
        self.assertEqual((seen.code, json.loads(seen.out)), (0, [1, 2]))

    def test_backtrace(self):
        for text, expected in (("1", 1), ("0", 0)):
            self.check("backtrace", text, QSQL, lambda s: (s.code, s.logs), (1, expected), fail=True)
        self.assertEqual(self.invoke(["1+1"], QSQL, fail=True).logs, 1)

    def test_prints(self):
        for context, fail in itertools.product(({}, QSQL), (False, True)):
            def observe(seen):
                return seen.prints, seen.err.startswith("printed\n"), "CKI" in seen.call.query, "printed" in seen.out
            for text, parsed in CASES["prints"].valid:
                expected = (1, True, True, False) if parsed else (0, False, False, False)
                self.check("prints", text, context, observe, expected, fail=fail)
            self.assertEqual(observe(self.invoke(["1+1"], context, fail=fail)), (1, True, True, False))
            # Raw sends the query untouched.
            for text, _ in CASES["prints"].valid:
                self.check("prints", text, {**context, "KX_RAW": "1"}, observe, (0, False, False, False), fail=fail)

    def test_file_and_q_file(self):
        exact = {**QSQL, "PRINTS": "0"}  # prints wrap the file; see test_prints_in_file_mode
        with tempfile.TemporaryDirectory() as directory:
            path = os.path.join(directory, "query.q")
            Path(path).write_text("t:1;\nt", encoding="utf-8")
            def observe(seen):
                return seen.code, seen.out, seen.call.query
            expected = (0, "Loaded\n", "t:1;\nt")
            self.check("file", path, exact, observe, expected, argv=())
            self.check("q_file", "1", exact, observe, expected, argv=(path,))
            # The explicit argument wins, whatever the variable says.
            for cli, q_file in itertools.product(("cki", "ckite"), ("1", "0", "invalid")):
                with self.subTest(cli=cli, q_file=q_file):
                    seen = self.invoke(["--file", path], {**exact, "Q_FILE": q_file}, cli)
                    self.assertEqual(observe(seen), expected)
            # KX_QUERY provides the path only in cki.
            seen = self.invoke([], {**exact, "Q_FILE": "1", "KX_QUERY": path})
            self.assertEqual(observe(seen), expected)
            # Q_FILE=0 is off: cki reads a positional file as a classified query.
            self.assertNotEqual(self.invoke([path], {**exact, "Q_FILE": "0"}).out, "Loaded\n")

    def test_prints_in_file_mode(self):
        with tempfile.TemporaryDirectory() as directory:
            path = os.path.join(directory, "query.q")
            Path(path).write_text("t:1;\nt", encoding="utf-8")
            for text, parsed in CASES["prints"].valid:
                def observe(seen):
                    return seen.out, seen.err, seen.prints, seen.call.query == "t:1;\nt", "\nt:1;\nt\n" in seen.call.query
                expected = ("Loaded\n", "printed\n", 1, False, True) if parsed else ("Loaded\n", "", 0, True, False)
                self.check("prints", text, QSQL, observe, expected, argv=("--file", path))

    def test_output(self):
        for output_format, context in itertools.product(("csv", "json", "yaml"), ({}, QSQL)):
            if output_format == "yaml" and context:
                continue  # simple_table is not supported in yaml by design
            for cli in ("cki", "ckite"):
                with self.subTest(format=output_format, cli=cli), tempfile.TemporaryDirectory() as directory:
                    path = Path(directory) / "out"
                    argv = ["--format", output_format, "1+1"]
                    direct = self.invoke(argv, context, cli)
                    seen = self.invoke(["--output", str(path), *argv], context, cli)
                    self.assertEqual((seen.code, seen.out), (0, ""), seen.err)
                    self.assertEqual(path.read_bytes().decode(), direct.out)

    def test_query_sources_and_precedence(self):
        query = lambda seen: seen.call.query
        raw = {"KX_RAW": "1"}
        self.assertEqual(query(self.invoke([], {**raw, "KX_QUERY": "2+2"}, stdin="3+3")), "2+2")
        self.assertEqual(query(self.invoke(["1+1"], {**raw, "KX_QUERY": "2+2"}, stdin="3+3")), "1+1")
        self.assertEqual(query(self.invoke([], {**raw, "KX_QUERY": " "}, stdin="3+3")), "3+3")
        self.assertEqual(query(self.invoke([], {**raw, "KX_QUERY": "2+2"}, "ckite", stdin="3+3")), "3+3")

    def test_host_and_token_come_from_authentication(self):
        seen = self.invoke(["1+1"], {"KX_HOST": "https://other.example", "KX_TOKEN": "other"})
        self.assertEqual((seen.call.env["KX_HOST"], seen.call.env["KX_TOKEN"]), ("https://kx.example", "t"))
        for name in ("KX_HOST", "KX_TOKEN"):
            with patch.dict(os.environ, {name: " value "}, clear=True):
                self.assertEqual(ckite.required_env(name), "value")
            with patch.dict(os.environ, {name: " "}, clear=True), self.assertRaises(ckite.CKIError):
                ckite.required_env(name)

    def test_credentials(self):
        with patch.dict(os.environ, {"CKIA_CREDENTIALS": "/tmp/c.json"}, clear=True):
            self.assertEqual(ckia.credentials_path(), Path("/tmp/c.json"))
        with patch.dict(os.environ, {"CKIA_CREDENTIALS": "", "XDG_CONFIG_HOME": "/x"}, clear=True):
            self.assertEqual(ckia.credentials_path(), Path("/x/cki-authentication/credentials.json"))


class UsageErrorTests(ChainHarness):
    def test_invalid_values_fail_before_authentication(self):
        checked = set()
        for name, case in CASES.items():
            option = ckiopts.OPTIONS[name]
            argv = [] if name == "file" else ["1+1"]
            for text in case.invalid:
                sources = []
                if option.env:
                    sources += [(cli, [], {**case.context, option.env: text}) for cli in ("cki", "ckite")]
                if not option.switch:
                    sources += [(cli, flag_tokens(option, text), case.context) for cli in option.flag_in]
                for cli, flags, env in sources:
                    if (name, cli) == ("profile", "ckite"):
                        continue  # ckite has no profile
                    with self.subTest(option=name, cli=cli, flags=flags, env=env):
                        self.assert_usage_error(self.invoke([*flags, *argv], env, cli))
                        checked.add(name)
        self.assertEqual(checked, {name for name, case in CASES.items() if case.invalid})

    def test_incompatible_combinations(self):
        both = ("cki", "ckite")
        cases = (
            # file mode
            (both, ["--file", "q.q"], {}, "qsql"),
            (both, ["--file", "q.q"], {"KX_RAW": "1"}, "KX_RAW"),
            (both, ["--file", "q.q"], {"KX_OUT_FORMAT": "json"}, "pretty"),
            (both, ["--file", "q.q", "--format", "csv"], {}, "pretty"),
            (both, ["--file", "q.q", "--output", "o"], {"KX_OUT_FORMAT": "csv"}, "--output"),
            (both, ["--file", "q.q", "1+1"], {}, "posicional"),
            (both, [], {"Q_FILE": "1"}, "Q_FILE=1"),
            (("cki",), ["--file", "q.q", "--raw"], {}, "--raw"),
            (("cki",), ["--file", "q.q", "--mode", "scratchpad"], {}, "qsql"),
            # raw
            (both, ["--output", "o", "1"], {"KX_RAW": "1"}, "--output"),
            (both, ["--format", "json", "1"], {"KX_RAW": "1"}, "--format"),
            (("cki",), ["--raw", "--format", "json", "1"], {}, "--format"),
            (("cki",), ["--raw", "--csv-separator", ";", "1"], {}, "--csv-separator"),
            # output and separator need a suitable format
            (both, ["--output", "o", "1"], {}, "--output"),
            (both, ["--output", "o", "--format", "pretty", "1"], {"KX_OUT_FORMAT": "csv"}, "--output"),
            (("cki",), ["--csv-separator", ";", "1"], {}, "--csv-separator"),
            # available daps
            (both, ["available", "daps", "--output", "o"], {}, "--output"),
            (both, ["available", "daps", "--format", "json"], {}, "--format"),
            (both, ["available", "daps", "--file", "q.q"], {}, "--file"),
            (both, ["available", "daps"], {"Q_FILE": "1"}, "Q_FILE"),
            (both, ["available", "daps"], {"KX_MODE": "scratchpad"}, "qsql"),
            (("cki",), ["available", "daps", "--raw"], {}, "--raw"),
            (("cki",), ["available", "daps", "--csv-separator", ";"], {}, "--csv-separator"),
            (("cki",), ["available", "daps"], {"KX_QUERY": "1"}, "KX_QUERY"),
            (("ckite",), ["available", "daps"], {"KX_MODE": ""}, "qsql"),
            (("cki",), ["1", "2"], {}, "indica"),
        )
        for clis, argv, env, message in cases:
            for cli in clis:
                mode = {} if argv == ["--file", "q.q"] and not env else {"KX_MODE": "qsql"}
                with self.subTest(cli=cli, argv=argv, env=env):
                    full = {"KX_ASSEMBLY": "a", "KX_INSTANCE": "i", **mode, **env}
                    self.assert_usage_error(self.invoke(argv, full, cli), message)

    def test_variables_that_do_not_apply_are_ignored(self):
        presentation = {"KX_OUT_FORMAT": "bad", "KX_CSV_SEPARATOR": "bad"}
        cases = (
            (["1+1"], {"KX_RAW": "1", **presentation}),
            (["1+1"], {"KX_OUT_FORMAT": "json", "KX_CSV_SEPARATOR": "bad"}),
            (["available", "daps"], {"KX_MODE": "qsql", "KX_RAW": "bad", "KX_BACKTRACE": "bad", **presentation}),
        )
        for (argv, env), cli in itertools.product(cases, ("cki", "ckite")):
            with self.subTest(cli=cli, argv=argv, env=env):
                seen = self.invoke(argv, env, cli)
                self.assertEqual(seen.code, 0, seen.err)

    def test_configuration_never_travels_as_arguments(self):
        seen = self.invoke(
            ["--mode", "qsql", "--assembly", "a", "--instance", "i", "--timeout", "9", "--client-timeout",
             "8", "--format", "csv", "--csv-separator", ";", "--no-backtrace", "1+1"])
        self.assertEqual((seen.code, seen.child.argv), (0, []), seen.err)
        self.assertEqual(
            {name: seen.child.env.get(ckiopts.OPTIONS[name].env) for name in ckiopts.FORWARDED},
            {"mode": "qsql", "profile": "dev", "assembly": "a", "instance": "i", "timeout": "9.0",
             "client_timeout": "8.0", "format": "csv", "csv_separator": ";", "raw": "0", "backtrace": "0",
             "prints": "1"})


if __name__ == "__main__":
    unittest.main()
