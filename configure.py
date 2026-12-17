#!/usr/bin/env python3
"""Create the cki profiles file by asking for each profile. The first one becomes the default."""

import json
import os
import sys

import ckiopts

REALM = "insights"


def ask(label, check):
    """Ask until check() accepts the answer."""
    while True:
        answer = input(f"{label}: ").strip()
        try:
            check(answer)
            return answer
        except ckiopts.OptionError as exc:
            print(f"  {exc}")


def ask_profile(taken):
    """Ask for the name and host of one profile, validating each as it is entered."""
    def check_name(text):
        ckiopts.parse_profile(text.lower(), {"host": "https://localhost", "realm": REALM})
        if text.lower() in taken:
            raise ckiopts.OptionError("ya hay un perfil con ese nombre")

    def check_host(text):
        ckiopts.parse_profile(name, {"host": text, "realm": REALM})

    name = ask("Nombre del perfil (por ejemplo, dev)", check_name).lower()
    host = ask("Host (por ejemplo, https://kx.example.com)", check_host).rstrip("/")
    return name, {"host": host, "realm": REALM, "client_id": ckiopts.DEFAULT_CLIENT_ID}


def ask_profiles():
    profiles = {}
    while True:
        name, entry = ask_profile(profiles)
        profiles[name] = entry
        if input("¿Añadir otro perfil? [s/N]: ").strip().lower() not in ("s", "si", "sí", "y", "yes"):
            return {"default": next(iter(profiles)), "profiles": profiles}


def main():
    path = ckiopts.profiles_path(os.environ)
    if path.exists() or path.is_symlink():
        print(f"Ya existe {path}; no se ha modificado. Edítalo o bórralo para empezar de nuevo.", file=sys.stderr)
        return 1
    print(f"Se creará {path}. El primer perfil será el predeterminado.\n")
    try:
        data = ask_profiles()
    except (EOFError, KeyboardInterrupt):
        print("\nCancelado; no se ha creado nada.", file=sys.stderr)
        return 1
    try:
        path.parent.mkdir(parents=True, exist_ok=True)
        with path.open("x", encoding="utf-8") as stream:  # never overwrites
            stream.write(json.dumps(data, indent=2, ensure_ascii=False) + "\n")
    except OSError as exc:
        print(f"No se pudo crear {path}: {exc.strerror}", file=sys.stderr)
        return 1
    print(f"\nCreado {path}. Perfil predeterminado: {data['default']}.\nSiguiente paso: ckia login")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
