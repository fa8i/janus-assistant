import argparse
import json
from pathlib import Path

from janus import paths
from janus.i18n import t
from janus.runtime import mcp_catalog
from janus.runtime.mcp_registry import MCPRegistry

from ..api import _base_url, _request_json
from ..format import COLOR_DIM, COLOR_ERROR, COLOR_RESET, COLOR_WARN, COLOR_ASSISTANT


def _load_registry() -> MCPRegistry:
    return MCPRegistry(store_path=paths.mcp_store_path())


def _runtime_up(args: argparse.Namespace) -> bool:
    try:
        _request_json("GET", f"{_base_url(args.host, args.port)}/health")
        return True
    except Exception:
        return False


STATE_LABELS = {
    "ready": ("OK", COLOR_ASSISTANT, ("ready", "lista")),
    "disabled": ("OFF", COLOR_DIM, ("disabled", "deshabilitada")),
    "needs_credentials": ("KEY", COLOR_WARN, ("needs credentials", "faltan credenciales")),
    "needs_auth": ("AUTH", COLOR_WARN, ("needs authentication", "falta autenticación")),
    "needs_install": ("PKG", COLOR_WARN, ("needs install", "falta instalar")),
    "needs_config": ("URL", COLOR_WARN, ("needs URL configured", "falta configurar URL")),
    "available": ("---", COLOR_DIM, ("available, not registered", "disponible, sin registrar")),
    "unknown": ("???", COLOR_DIM, ("registered, not in catalog", "registrada, fuera de catálogo")),
}


def _print_connector_line(s: dict, width: int, *, verbose: bool) -> None:
    tag, color, label = STATE_LABELS.get(s["state"], ("???", COLOR_DIM, (s["state"], s["state"])))
    star = "*" if s.get("recommended") and s["state"] == "available" else " "
    print(f" {star}{color}[{tag:>4}]{COLOR_RESET} {s['connector_id']:<{width}} {t(*label)}")
    if verbose and s.get("description"):
        print(f"          {COLOR_DIM}{s['description']}{COLOR_RESET}")
    if verbose and s.get("auth_type", "none") != "none":
        print(f"          {COLOR_DIM}{t('auth', 'auth')}: {mcp_catalog.auth_summary(s['connector_id'])}{COLOR_RESET}")
    if s["missing_env"]:
        print(
            f"          {COLOR_WARN}{t('missing', 'faltan')}: "
            f"{', '.join(s['missing_env'])}{COLOR_RESET} "
            + COLOR_DIM + t("(set them in .env)", "(añádelas en .env)") + COLOR_RESET
        )
    hints = {
        "needs_install": f"janus mcp install {s['connector_id']}",
        "available": f"janus mcp add {s['connector_id']}",
        "needs_auth": t("see: janus mcp info {id}", "mira: janus mcp info {id}", id=s["connector_id"]),
        "needs_config": (
            f"janus mcp add {s['connector_id']} --kind sse --description '...' "
            "--config-json '{\"url\": \"https://...\"}'"
        ),
    }
    if s["state"] in hints:
        print(f"          {COLOR_DIM}→ {hints[s['state']]}{COLOR_RESET}")


def cmd_mcp_status(args: argparse.Namespace) -> int:
    registry = _load_registry()
    states = mcp_catalog.all_connector_states(registry)
    verbose = bool(getattr(args, "verbose", False))
    print(t("MCP connectors", "Conectores MCP") + f"  ({paths.mcp_store_path()})\n")
    width = max(len(s["connector_id"]) for s in states) + 2
    by_category: dict = {}
    for s in states:
        by_category.setdefault(s["category"], []).append(s)
    for category in mcp_catalog.CATEGORIES:
        items = by_category.pop(category, [])
        if not items:
            continue
        print(f" {mcp_catalog.category_label(category)}")
        for s in items:
            _print_connector_line(s, width, verbose=verbose)
    for category, items in by_category.items():
        print(f" {category}")
        for s in items:
            _print_connector_line(s, width, verbose=verbose)
    print()
    print(COLOR_DIM + t(
        "OK ready · OFF disabled · KEY credentials · AUTH oauth pending · PKG install · URL config · --- not registered (* recommended)",
        "OK lista · OFF deshabilitada · KEY credenciales · AUTH oauth pendiente · PKG instalar · URL configurar · --- sin registrar (* recomendado)",
    ) + COLOR_RESET)
    if not verbose:
        print(COLOR_DIM + t("More detail: janus mcp status -v · janus mcp info <id>",
                            "Más detalle: janus mcp status -v · janus mcp info <id>") + COLOR_RESET)
    return 0


def cmd_mcp_info(args: argparse.Namespace) -> int:
    cid = args.connector_id
    spec = mcp_catalog.CATALOG.get(cid)
    state = mcp_catalog.connector_state(cid, _load_registry())
    if not spec and not state["registered"]:
        print(t("Unknown connector '{id}'.", "Conector desconocido '{id}'.", id=cid))
        return 1
    print(f"{state['name']}  ({cid})")
    if state["description"]:
        print(f"  {state['description']}")
    print(f"  {t('category', 'categoría')}: {mcp_catalog.category_label(state['category'])}")
    print(f"  {t('state', 'estado')}: {state['state']}")
    print(
        f"  installed={state['installed']} registered={state['registered']} "
        f"enabled={state['enabled']} command_ok={state['command_ok']}"
    )
    if spec:
        auth = spec.get("auth", {})
        if auth.get("type", "none") != "none":
            print(f"  {t('auth', 'auth')}: {mcp_catalog.auth_summary(cid)}")
            notes = t(auth.get("notes_en", ""), auth.get("notes_es", ""))
            if notes:
                print(f"  {COLOR_DIM}{notes}{COLOR_RESET}")
            from janus.i18n import get_lang

            steps = auth.get(f"setup_steps_{get_lang()}") or auth.get("setup_steps_en") or []
            if steps:
                print(f"  {t('one-time setup', 'configuración (una vez)')}:")
                for idx, step in enumerate(steps, start=1):
                    print(f"    {idx}. {step}")
            if auth.get("setup_command"):
                print(f"  {t('auth command', 'comando de auth')}: {auth['setup_command']}")
            troubleshoot = t(auth.get("troubleshoot_en", ""), auth.get("troubleshoot_es", ""))
            if troubleshoot:
                print(f"  {COLOR_WARN}{t('troubleshooting', 'solución de problemas')}: {troubleshoot}{COLOR_RESET}")
        for item in spec.get("env", []):
            mark = t("(required)", "(obligatoria)") if item.get("required") else t("(optional)", "(opcional)")
            print(f"  env {item['name']} {mark} {COLOR_DIM}{item.get('hint', '')}{COLOR_RESET}")
        if state["missing_env"]:
            print(f"  {COLOR_WARN}{t('missing now', 'faltan ahora')}: {', '.join(state['missing_env'])}{COLOR_RESET}")
        install = spec.get("install")
        if install:
            print(f"  {t('package', 'paquete')}: {install['manager']}:{install['package']}")
        elif spec.get("command") == "npx":
            print(f"  {t('runs via npx (no install step)', 'se ejecuta vía npx (sin instalación)')}")
    print(COLOR_DIM + f"  → janus mcp setup {cid} · janus mcp test {cid}" + COLOR_RESET)
    return 0


def cmd_mcp_doctor(args: argparse.Namespace) -> int:
    """Status + live tools/list probe of every enabled connector."""
    code = cmd_mcp_status(args)
    registry = _load_registry()
    enabled = [s for s in mcp_catalog.all_connector_states(registry) if s["enabled"]]
    if not enabled:
        print("\n" + t("No enabled connectors to probe.", "No hay conectores habilitados que probar."))
        return code
    print("\n" + t("Probing enabled connectors (tools/list)...", "Probando conectores habilitados (tools/list)..."))
    failures = 0
    for s in enabled:
        result = registry.probe(connector_id=s["connector_id"], sandbox_dir=paths.sandbox_dir())
        if result.get("ok"):
            tools = (result.get("result") or {}).get("tools", [])
            print(f"  {COLOR_ASSISTANT}[OK]{COLOR_RESET} {s['connector_id']}: {len(tools)} tools")
        else:
            failures += 1
            print(f"  {COLOR_ERROR}[FAIL]{COLOR_RESET} {s['connector_id']}: {str(result.get('error', ''))[:120]}")
            print(f"        {COLOR_DIM}→ janus mcp test {s['connector_id']}{COLOR_RESET}")
    return 2 if failures else 0


def cmd_mcp_list(args: argparse.Namespace) -> int:
    if getattr(args, "json", False):
        try:
            response = _request_json("GET", f"{_base_url(args.host, args.port)}/mcp/connectors")
        except RuntimeError:
            response = {"connectors": _load_registry().list_connectors(), "source": "local store (runtime down)"}
        print(json.dumps(response, ensure_ascii=True, indent=2))
        return 0
    return cmd_mcp_status(args)


def cmd_mcp_setup(args: argparse.Namespace) -> int:
    """Guided per-connector setup (same flow as onboarding), any time."""
    from .onboard import configure_connector_interactive

    mode = getattr(args, "mode", "auto") or "auto"
    headless = None if mode == "auto" else (mode == "headless")
    return configure_connector_interactive(args.connector_id, headless=headless)


def cmd_mcp_install(args: argparse.Namespace) -> int:
    connector_id = args.connector_id
    print(t("Installing '{id}'...", "Instalando '{id}'...", id=connector_id))
    result = mcp_catalog.install_catalog_package(connector_id)
    if result.get("skipped"):
        print(t("Nothing to install for this connector.", "Este conector no requiere instalación."))
        return 0
    if not result.get("ok"):
        print(f"{COLOR_ERROR}{t('Install failed', 'Instalación fallida')}: {result.get('error', '')}{COLOR_RESET}")
        tail = result.get("stderr_tail")
        if tail:
            print(COLOR_DIM + tail + COLOR_RESET)
        return 1
    print(t("Installed {pkg} into {dir}", "Instalado {pkg} en {dir}",
            pkg=result.get("package", ""), dir=result.get("target_dir", "")))
    if connector_id in mcp_catalog.CATALOG:
        print(COLOR_DIM + t(
            "Next: janus mcp add {id}  (register + enable), then janus mcp test {id}",
            "Siguiente: janus mcp add {id}  (registrar + habilitar), después janus mcp test {id}",
            id=connector_id,
        ) + COLOR_RESET)
    return 0


def cmd_mcp_test(args: argparse.Namespace) -> int:
    registry = _load_registry()
    try:
        registry.get(args.connector_id)
    except KeyError:
        print(t(
            "Connector '{id}' is not registered. Run: janus mcp add {id}",
            "El conector '{id}' no está registrado. Ejecuta: janus mcp add {id}",
            id=args.connector_id,
        ))
        return 1

    # Fail fast with guidance instead of spawning a server that will hang
    # waiting for credentials/authorization (e.g. Gmail without its OAuth run).
    pre = mcp_catalog.connector_state(args.connector_id, registry)
    if not getattr(args, "force", False) and pre["state"] in {"needs_credentials", "needs_auth", "needs_config"}:
        if pre["missing_env"]:
            print(f"{COLOR_WARN}[{t('BLOCKED', 'BLOQUEADO')}]{COLOR_RESET} " + t(
                "missing env vars: {v} — set them in {e}",
                "faltan variables: {v} — defínelas en {e}",
                v=", ".join(pre["missing_env"]), e=str(paths.env_file()),
            ))
        elif pre["state"] == "needs_auth":
            print(f"{COLOR_WARN}[{t('BLOCKED', 'BLOQUEADO')}]{COLOR_RESET} " + t(
                "authentication pending — run the guided setup: janus mcp setup {id}",
                "autenticación pendiente — lanza el asistente guiado: janus mcp setup {id}", id=args.connector_id,
            ))
        else:
            print(f"{COLOR_WARN}[{t('BLOCKED', 'BLOQUEADO')}]{COLOR_RESET} " + t(
                "no real URL configured yet", "aún no hay una URL real configurada",
            ))
        print(COLOR_DIM + t("Probe anyway with: janus mcp test {id} --force",
                            "Fuerza la prueba con: janus mcp test {id} --force", id=args.connector_id) + COLOR_RESET)
        return 2

    print(t("Probing '{id}' with tools/list...", "Probando '{id}' con tools/list...", id=args.connector_id))
    result = registry.probe(connector_id=args.connector_id, sandbox_dir=paths.sandbox_dir())
    if result.get("ok"):
        tools = (result.get("result") or {}).get("tools", [])
        print(f"{COLOR_ASSISTANT}[OK]{COLOR_RESET} " + t("{n} tools exposed", "{n} tools expuestas", n=len(tools)))
        for tool in tools[:15]:
            print(f"  - {tool.get('name', '?')}{COLOR_DIM} {str(tool.get('description', ''))[:70]}{COLOR_RESET}")
        if len(tools) > 15:
            print(COLOR_DIM + f"  ... +{len(tools) - 15}" + COLOR_RESET)
        return 0
    print(f"{COLOR_ERROR}[FAIL]{COLOR_RESET} {result.get('error', 'unknown error')}")
    stderr = str(result.get("stderr", "")).strip()
    if stderr:
        print(COLOR_DIM + stderr[:1500] + COLOR_RESET)
    state = mcp_catalog.connector_state(args.connector_id, registry)
    if state["missing_env"]:
        print(COLOR_WARN + t(
            "Missing env vars: {vars} — set them in {env}",
            "Faltan variables: {vars} — añádelas en {env}",
            vars=", ".join(state["missing_env"]), env=str(paths.env_file()),
        ) + COLOR_RESET)
    elif state["state"] == "needs_install":
        print(COLOR_DIM + f"→ janus mcp install {args.connector_id}" + COLOR_RESET)
    return 1


def _upsert_via_runtime_or_store(args: argparse.Namespace, *, connector_id: str, kind: str,
                                 description: str, config: dict, enable: bool) -> None:
    if _runtime_up(args):
        base = _base_url(args.host, args.port)
        _request_json("POST", f"{base}/mcp/connectors", {
            "connector_id": connector_id, "kind": kind, "description": description, "config": config,
        })
        if enable:
            _request_json("POST", f"{base}/mcp/connectors/{connector_id}/enable")
    else:
        registry = _load_registry()
        registry.upsert(connector_id=connector_id, kind=kind, description=description, config=config)
        if enable:
            registry.enable(connector_id)
        print(COLOR_DIM + t(
            "Runtime is not running: saved to local store; it will load on next start.",
            "El runtime no está activo: guardado en el store local; se cargará en el próximo arranque.",
        ) + COLOR_RESET)


def cmd_mcp_add(args: argparse.Namespace) -> int:
    connector_id = args.connector_id
    spec = mcp_catalog.CATALOG.get(connector_id)
    if spec and not args.config_json:
        config = mcp_catalog.build_default_config(connector_id)
        kind = spec["kind"]
        description = spec["name"] + " — " + mcp_catalog.catalog_description(connector_id)
        if not mcp_catalog.is_installed(connector_id) and spec.get("install"):
            print(t(
                "'{id}' is not installed yet; installing first...",
                "'{id}' no está instalado aún; instalando primero...", id=connector_id,
            ))
            result = mcp_catalog.install_catalog_package(connector_id)
            if not result.get("ok") and not result.get("skipped"):
                print(f"{COLOR_ERROR}{t('Install failed', 'Instalación fallida')}: {result.get('error', '')}{COLOR_RESET}")
                return 1
    else:
        if not args.kind or not args.description:
            raise RuntimeError(
                "--kind and --description are required for connectors outside the catalog"
            )
        kind = args.kind
        description = args.description
        config = {}
        if args.config_json:
            config = json.loads(args.config_json)
            if not isinstance(config, dict):
                raise RuntimeError("--config-json must be a JSON object")

    _upsert_via_runtime_or_store(
        args, connector_id=connector_id, kind=kind, description=description,
        config=config, enable=not args.disabled,
    )
    state = mcp_catalog.connector_state(connector_id, _load_registry())
    print(t("Registered '{id}' (state: {state}).", "Registrado '{id}' (estado: {state}).",
            id=connector_id, state=state["state"]))
    if state["state"] in {"needs_credentials", "needs_auth", "needs_install", "needs_config"}:
        print(COLOR_WARN + t(
            "Pending: {s}. Run the guided setup: janus mcp setup {id}",
            "Pendiente: {s}. Lanza el asistente guiado: janus mcp setup {id}",
            s=state["state"], id=connector_id,
        ) + COLOR_RESET)
    else:
        print(COLOR_DIM + f"→ janus mcp test {connector_id}" + COLOR_RESET)
    return 0


def cmd_mcp_toggle(args: argparse.Namespace, action: str) -> int:
    if _runtime_up(args):
        base = _base_url(args.host, args.port)
        response = _request_json("POST", f"{base}/mcp/connectors/{args.connector_id}/{action}")
        print(json.dumps(response, ensure_ascii=True, indent=2))
        return 0
    registry = _load_registry()
    try:
        record = registry.enable(args.connector_id) if action == "enable" else registry.disable(args.connector_id)
    except KeyError:
        print(t("Connector '{id}' not found.", "Conector '{id}' no encontrado.", id=args.connector_id))
        return 1
    print(json.dumps({"status": "ok (local store, runtime down)", "connector": record}, ensure_ascii=True, indent=2))
    return 0


def cmd_mcp_remove(args: argparse.Namespace) -> int:
    """Unregister a connector (keeps installed files and credentials)."""
    if _runtime_up(args):
        base = _base_url(args.host, args.port)
        response = _request_json("DELETE", f"{base}/mcp/connectors/{args.connector_id}")
        print(json.dumps(response, ensure_ascii=True, indent=2))
        return 0
    registry = _load_registry()
    try:
        registry.remove(args.connector_id)
    except KeyError:
        print(t("Connector '{id}' not found.", "Conector '{id}' no encontrado.", id=args.connector_id))
        return 1
    print(t(
        "Unregistered '{id}' (local store, runtime down). Installed files kept; "
        "full removal: janus mcp uninstall {id}",
        "Desregistrado '{id}' (store local, runtime parado). Ficheros instalados conservados; "
        "borrado completo: janus mcp uninstall {id}",
        id=args.connector_id,
    ))
    return 0


def cmd_mcp_uninstall(args: argparse.Namespace) -> int:
    """Full removal: unregister + delete the isolated install + point at auth
    artifacts so the user can wipe credentials too."""
    import shutil as _shutil
    import sys

    cid = args.connector_id
    registry = _load_registry()
    spec = mcp_catalog.CATALOG.get(cid)

    registered = True
    try:
        registry.get(cid)
    except KeyError:
        registered = False

    install_dir = paths.integrations_dir() / cid
    artifacts = []
    if spec:
        auth = spec.get("auth", {})
        for key in ("check_path", "keys_path"):
            if auth.get(key):
                artifacts.append(str(Path(auth[key]).expanduser().parent))
    artifacts = sorted(set(artifacts))

    print(t("Uninstall plan for '{id}':", "Plan de desinstalación de '{id}':", id=cid))
    print(f"  - {t('unregister connector', 'desregistrar el conector')}: "
          + (t("yes", "sí") if registered else t("(not registered)", "(no registrado)")))
    print(f"  - {t('delete isolated install', 'borrar la instalación aislada')}: "
          + (str(install_dir) if install_dir.exists() else t("(nothing installed)", "(nada instalado)")))
    if artifacts:
        print("  - " + t("credentials/auth artifacts (NOT deleted automatically):",
                         "credenciales/artefactos de auth (NO se borran automáticamente):"))
        for item in artifacts:
            print(f"      {item}")

    if not getattr(args, "yes", False):
        if not sys.stdin.isatty():
            print(t("Refusing to uninstall without confirmation (use --yes).",
                    "No desinstalo sin confirmación (usa --yes)."))
            return 1
        answer = input(t("Proceed? (y/N): ", "¿Continuar? (y/N): ")).strip().lower()
        if answer not in {"y", "yes", "s", "si", "sí"}:
            print(t("Cancelled; nothing changed.", "Cancelado; no se ha cambiado nada."))
            return 1

    if registered:
        if _runtime_up(args):
            base = _base_url(args.host, args.port)
            _request_json("DELETE", f"{base}/mcp/connectors/{cid}")
        else:
            registry.remove(cid)
        print(t("Unregistered.", "Desregistrado."))
    if install_dir.exists():
        _shutil.rmtree(install_dir, ignore_errors=True)
        print(t("Deleted {p}.", "Borrado {p}.", p=str(install_dir)))
    if artifacts:
        print(COLOR_DIM + t(
            "To wipe its credentials too, delete manually: {a}",
            "Para borrar también sus credenciales, elimina a mano: {a}",
            a=" · ".join(f"rm -rf {item}" for item in artifacts),
        ) + COLOR_RESET)
    print(t("'{id}' uninstalled. Reinstall any time: janus mcp setup {id}",
            "'{id}' desinstalado. Reinstálalo cuando quieras: janus mcp setup {id}", id=cid))
    return 0
