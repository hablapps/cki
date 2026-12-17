#!/usr/bin/env python3
"""Authenticate to KX Insights and hand out access tokens to wrappers."""

import argparse
import getpass
import json
import math
import os
import stat
import sys
import tempfile
import time
from pathlib import Path
from urllib.error import HTTPError
from urllib.parse import urlencode
from urllib.request import Request, urlopen

import ckiopts

REDIRECT_URI = "urn:ietf:wg:oauth:2.0:oob"
TOKEN_TIMEOUT = 30


class CKIAError(Exception):
    pass


class LoginRequired(CKIAError):
    pass


class OAuthError(Exception):
    def __init__(self, code):
        self.code = code


def selected_profile():
    try:
        name = ckiopts.value("profile", os.environ)
        return ckiopts.load_profiles(os.environ)[1][name]
    except ckiopts.OptionError as exc:
        raise CKIAError(str(exc)) from None


def credentials_path():
    override = os.environ.get("CKIA_CREDENTIALS")
    if override:
        return Path(override).expanduser()
    config_home = Path(os.environ.get("XDG_CONFIG_HOME") or Path.home() / ".config").expanduser()
    return config_home / "cki-authentication" / "credentials.json"


def endpoint(profile, action):
    return f"{profile.issuer}/protocol/openid-connect/{action}"


def authorization_url(profile):
    return endpoint(profile, "auth") + "?" + urlencode(
        {
            "client_id": profile.client_id,
            "redirect_uri": REDIRECT_URI,
            "response_type": "code",
            "scope": "openid profile email",
        }
    )


def load_store(path):
    try:
        info = path.lstat()
    except FileNotFoundError:
        return {}
    except OSError:
        raise CKIAError(f"no se pudo acceder al almacén de credenciales: {path}") from None
    if not stat.S_ISREG(info.st_mode):
        raise CKIAError("el almacén de credenciales debe ser un fichero regular")
    try:
        path.chmod(0o600)
        with path.open(encoding="utf-8") as stream:
            store = json.load(stream)
    except (OSError, UnicodeDecodeError, json.JSONDecodeError):
        raise CKIAError(f"no se pudo leer el almacén de credenciales: {path}") from None
    if not isinstance(store, dict):
        raise CKIAError("el almacén de credenciales debe contener un objeto JSON")
    return store


def save_store(path, store):
    temporary = None
    try:
        path.parent.mkdir(parents=True, exist_ok=True, mode=0o700)
        fd, temporary = tempfile.mkstemp(prefix=f".{path.name}.", dir=path.parent)
        with os.fdopen(fd, "w", encoding="utf-8") as stream:
            os.fchmod(stream.fileno(), 0o600)
            json.dump(store, stream, ensure_ascii=False, separators=(",", ":"))
            stream.write("\n")
            stream.flush()
            os.fsync(stream.fileno())
        os.replace(temporary, path)
    except OSError:
        raise CKIAError(f"no se pudo guardar el almacén de credenciales: {path}") from None
    finally:
        if temporary is not None:
            try:
                os.unlink(temporary)
            except FileNotFoundError:
                pass


def oauth_error_code(body):
    try:
        error = json.loads(body).get("error")
    except (json.JSONDecodeError, UnicodeDecodeError, AttributeError):
        return None
    if isinstance(error, str) and error.isascii() and error.replace("_", "").isalnum():
        return error
    return None


def request_tokens(profile, form):
    request = Request(
        endpoint(profile, "token"),
        data=urlencode(form).encode(),
        headers={"Accept": "application/json", "Content-Type": "application/x-www-form-urlencoded"},
        method="POST",
    )
    try:
        with urlopen(request, timeout=TOKEN_TIMEOUT) as response:
            body = response.read()
    except HTTPError as exc:
        try:
            body = exc.read()
        finally:
            exc.close()
        raise OAuthError(oauth_error_code(body) or f"http_{exc.code}") from None
    except OSError:
        raise CKIAError("no se pudo contactar con el proveedor de autenticación") from None
    try:
        result = json.loads(body)
    except (json.JSONDecodeError, UnicodeDecodeError):
        raise CKIAError("respuesta JSON inválida del proveedor de autenticación") from None
    if not isinstance(result, dict):
        raise CKIAError("respuesta inválida del proveedor de autenticación")
    if "error" in result:
        raise OAuthError(oauth_error_code(body) or "unknown_error")
    return result


def finite_number(value):
    if isinstance(value, bool) or not isinstance(value, (int, float)):
        return False
    try:
        return math.isfinite(value)
    except OverflowError:
        return False


def valid_token(value):
    return isinstance(value, str) and bool(value) and all(33 <= ord(char) <= 126 for char in value)


def token_record(response, now, previous=None):
    access_token = response.get("access_token")
    refresh_token = response.get("refresh_token", (previous or {}).get("refresh_token"))
    id_token = response.get("id_token", (previous or {}).get("id_token"))
    expires_in = response.get("expires_in")
    if not valid_token(access_token):
        raise CKIAError("el proveedor no devolvió un access token válido")
    if not valid_token(refresh_token):
        raise CKIAError("el proveedor no devolvió un refresh token válido")
    if not valid_token(id_token):
        raise CKIAError("el proveedor no devolvió un ID token válido")
    if not finite_number(expires_in) or expires_in < 0:
        raise CKIAError("el proveedor devolvió un expires_in inválido")

    record = {
        "access_token": access_token,
        "refresh_token": refresh_token,
        "id_token": id_token,
        "expires_at": now + expires_in,
    }
    if "refresh_expires_in" in response:
        refresh_expires_in = response["refresh_expires_in"]
        if not finite_number(refresh_expires_in) or refresh_expires_in < 0:
            raise CKIAError("el proveedor devolvió un refresh_expires_in inválido")
        record["refresh_expires_at"] = now + refresh_expires_in
    elif previous and refresh_token == previous.get("refresh_token"):
        if "refresh_expires_at" in previous:
            record["refresh_expires_at"] = previous["refresh_expires_at"]
    return record


def login(profile):
    if not sys.stdin.isatty():
        raise CKIAError("login requiere una terminal interactiva")
    path = credentials_path()
    store = load_store(path)
    print(f"Abre esta URL y autentícate:\n{authorization_url(profile)}", file=sys.stderr)
    try:
        code = getpass.getpass("AUTH_CODE: ").strip()
    except EOFError:
        raise CKIAError("login cancelado") from None
    if not code:
        raise CKIAError("AUTH_CODE vacío; login cancelado")
    try:
        response = request_tokens(
            profile,
            {
                "grant_type": "authorization_code",
                "client_id": profile.client_id,
                "redirect_uri": REDIRECT_URI,
                "code": code,
            },
        )
    except OAuthError:
        raise CKIAError("el proveedor rechazó el login") from None
    store[profile.name] = {**token_record(response, time.time()), "issuer": profile.issuer}
    save_store(path, store)
    print(f"ckia: login completado para {profile.name}", file=sys.stderr)


def get_token(profile):
    path = credentials_path()
    store = load_store(path)
    record = store.get(profile.name)
    now = time.time()
    if not isinstance(record, dict):
        raise LoginRequired(f"ejecuta `ckia login` para el perfil {profile.name}")

    # Never send tokens to a server other than the one that issued them.
    if record.get("issuer") != profile.issuer:
        raise LoginRequired(
            f"los tokens guardados no corresponden al servidor actual del perfil {profile.name}; "
            "ejecuta `ckia login`"
        )

    access_token = record.get("access_token")
    expires_at = record.get("expires_at")
    if (
        valid_token(access_token)
        and finite_number(expires_at)
        and expires_at > now
    ):
        return {"host": profile.host, "access_token": access_token, "expires_at": expires_at}

    refresh_token = record.get("refresh_token")
    refresh_expires_at = record.get("refresh_expires_at")
    if not valid_token(refresh_token):
        raise LoginRequired(f"ejecuta `ckia login` para el perfil {profile.name}")
    if finite_number(refresh_expires_at) and refresh_expires_at <= now:
        raise LoginRequired(f"el refresh token ha caducado; ejecuta `ckia login` para {profile.name}")

    try:
        response = request_tokens(
            profile,
            {"grant_type": "refresh_token", "client_id": profile.client_id, "refresh_token": refresh_token},
        )
    except OAuthError as exc:
        if exc.code == "invalid_grant":
            raise LoginRequired(f"no se pudo renovar; ejecuta `ckia login` para {profile.name}") from None
        raise CKIAError("no se pudo renovar el token; inténtalo de nuevo") from None
    store[profile.name] = {**token_record(response, time.time(), record), "issuer": profile.issuer}
    # ponytail: no inter-process lock; concurrent refreshes can race on rotation, use a broker if callers overlap.
    save_store(path, store)
    return {
        "host": profile.host,
        "access_token": store[profile.name]["access_token"],
        "expires_at": store[profile.name]["expires_at"],
    }


def main(argv=None):
    parser = argparse.ArgumentParser(prog="ckia", description="Autenticación de usuario para KX Insights.")
    commands = parser.add_subparsers(dest="command", required=True)
    commands.add_parser("login", help="inicia sesión y guarda los tokens del perfil")
    commands.add_parser("token", help="emite JSON con host, access token y expiración")
    args = parser.parse_args(argv)
    try:
        profile = selected_profile()
        if args.command == "login":
            login(profile)
        else:
            print(json.dumps(get_token(profile), separators=(",", ":")))
    except LoginRequired as exc:
        print(f"LOGIN_REQUIRED: {exc}", file=sys.stderr)
        return 1
    except CKIAError as exc:
        print(f"ckia: {exc}", file=sys.stderr)
        return 1
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
