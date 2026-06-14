"""`janus profile` — isolated configuration homes (personal vs clean vs test).

A profile is just a named JANUS_HOME directory. Switching profiles never
touches the data of other profiles; removing one only unregisters it.
"""

import argparse

from janus import paths
from janus.i18n import t

from ..format import COLOR_ASSISTANT, COLOR_DIM, COLOR_RESET, COLOR_WARN


def cmd_profile_list(_args: argparse.Namespace) -> int:
    data = paths.load_profiles()
    source = paths.home_source()
    print(t("Profiles", "Perfiles") + f"  ({paths.profiles_file()})")
    if not data["profiles"]:
        print(COLOR_DIM + t(
            "  (none) — create one with: janus profile create <name>",
            "  (ninguno) — crea uno con: janus profile create <nombre>",
        ) + COLOR_RESET)
    for name, home in sorted(data["profiles"].items()):
        marker = f" {COLOR_ASSISTANT}*{COLOR_RESET}" if data.get("active") == name else "  "
        print(f"{marker} {name:<16} {COLOR_DIM}{home}{COLOR_RESET}")
    print()
    print(t("Active home", "Home activo") + f": {paths.janus_home()}  {COLOR_DIM}({source}){COLOR_RESET}")
    if source == "env":
        print(COLOR_DIM + t(
            "JANUS_HOME is set in the environment and overrides profiles.",
            "JANUS_HOME está definido en el entorno y tiene prioridad sobre los perfiles.",
        ) + COLOR_RESET)
    return 0


def cmd_profile_create(args: argparse.Namespace) -> int:
    from pathlib import Path

    home = Path(args.path).expanduser() if args.path else None
    try:
        created = paths.create_profile(args.name, home, activate=bool(args.use))
    except ValueError as exc:
        print(f"error: {exc}")
        return 1
    print(t("Profile '{n}' created at {p}", "Perfil '{n}' creado en {p}", n=args.name, p=str(created)))
    if args.use:
        print(t("Now active. All janus commands use this home.",
                "Ahora activo. Todos los comandos janus usan este home."))
    else:
        print(COLOR_DIM + t(
            "Activate it with: janus profile use {n}  (or one-off: JANUS_PROFILE={n} janus ...)",
            "Actívalo con: janus profile use {n}  (o puntual: JANUS_PROFILE={n} janus ...)",
            n=args.name,
        ) + COLOR_RESET)
    return 0


def cmd_profile_use(args: argparse.Namespace) -> int:
    if args.name in {"none", "default", "-"}:
        paths.set_active_profile(None)
        print(t(
            "No active profile: janus falls back to checkout/XDG resolution.",
            "Sin perfil activo: janus vuelve a la resolución checkout/XDG.",
        ))
        return 0
    try:
        paths.set_active_profile(args.name)
    except KeyError:
        print(t(
            "Unknown profile '{n}'. List them with: janus profile list",
            "Perfil desconocido '{n}'. Lístalos con: janus profile list", n=args.name,
        ))
        return 1
    print(t("Active profile: {n} ({p})", "Perfil activo: {n} ({p})",
            n=args.name, p=str(paths.janus_home())))
    return 0


def cmd_profile_show(_args: argparse.Namespace) -> int:
    name = paths.active_profile_name()
    print(t("Active profile", "Perfil activo") + f": {name or t('(none)', '(ninguno)')}")
    print(f"JANUS_HOME: {paths.janus_home()}  ({paths.home_source()})")
    info = paths.detect_existing_config()
    if info["looks_configured"]:
        print(t(
            "Existing configuration detected: {k} env keys, {c} enabled MCP connectors.",
            "Configuración existente detectada: {k} claves en .env, {c} conectores MCP habilitados.",
            k=info["env_keys_set"], c=info["connectors_enabled"],
        ))
    else:
        print(t("This home is pristine (no configuration yet).",
                "Este home está virgen (sin configuración todavía)."))
    return 0


def cmd_profile_remove(args: argparse.Namespace) -> int:
    import shutil
    import sys

    registered_home = paths.profile_home(args.name)
    delete_data = bool(getattr(args, "delete_data", False))

    if delete_data:
        if registered_home is None:
            print(t("Profile '{n}' was not registered.", "El perfil '{n}' no estaba registrado.", n=args.name))
            return 1
        if registered_home == paths.janus_home() and paths.is_checkout_mode():
            print(t("Refusing to delete a checkout home.", "Me niego a borrar un home que es un checkout."))
            return 1
        print(COLOR_WARN + t(
            "This will PERMANENTLY delete {p} — keys, memory, databases, MCP installs.",
            "Esto borrará PERMANENTEMENTE {p} — claves, memoria, bases de datos, MCPs instalados.",
            p=str(registered_home),
        ) + COLOR_RESET)
        if not sys.stdin.isatty():
            print(t("Refusing to delete data without an interactive confirmation.",
                    "No borro datos sin confirmación interactiva."))
            return 1
        typed = input(t("Type the profile name to confirm: ", "Escribe el nombre del perfil para confirmar: ")).strip()
        if typed != args.name:
            print(t("Confirmation did not match; nothing deleted.",
                    "La confirmación no coincide; no se ha borrado nada."))
            return 1

    home = paths.remove_profile(args.name)
    if home is None:
        print(t("Profile '{n}' was not registered.", "El perfil '{n}' no estaba registrado.", n=args.name))
        return 1

    if delete_data:
        shutil.rmtree(home, ignore_errors=True)
        print(t("Profile '{n}' removed and its data deleted ({p}).",
                "Perfil '{n}' eliminado y sus datos borrados ({p}).", n=args.name, p=str(home)))
        return 0

    print(t(
        "Profile '{n}' unregistered. Its data remains at {p} "
        "(use --delete-data to remove it, or delete the folder manually).",
        "Perfil '{n}' desregistrado. Sus datos siguen en {p} "
        "(usa --delete-data para borrarlos, o elimina la carpeta a mano).",
        n=args.name, p=str(home),
    ))
    print(COLOR_WARN + t("No files were deleted.", "No se ha borrado ningún archivo.") + COLOR_RESET)
    return 0
