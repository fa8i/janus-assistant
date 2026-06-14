import argparse
import json
import sys
from typing import Any, Dict, List, Optional

try:
    import readline  # type: ignore
except Exception:  # pragma: no cover
    readline = None

try:
    from prompt_toolkit import PromptSession
    from prompt_toolkit.formatted_text import ANSI
    from prompt_toolkit.history import FileHistory
    from prompt_toolkit.key_binding import KeyBindings
except Exception:  # pragma: no cover
    PromptSession = None  # type: ignore[assignment]
    ANSI = None  # type: ignore[assignment]
    FileHistory = None  # type: ignore[assignment]
    KeyBindings = None  # type: ignore[assignment]

from ..api import _base_url, _request_json, _stream_ndjson
from ..config import HISTORY_PATH
from ..format import (
    COLOR_ASSISTANT,
    COLOR_DIM,
    COLOR_ERROR,
    COLOR_MAGENTA,
    COLOR_RESET,
    COLOR_USER,
    COLOR_WARN,
    _clean_display_text,
    _print_chat_message,
    _print_repl_banner,
)
from ..utils import (
    _apply_permission_decision,
    _new_session_id,
    _resolve_permission_interactively,
    _start_proactive_event_poller,
)
from .system import cmd_doctor
from janus.runtime.model_defaults import (
    PROVIDERS,
    format_model_preset,
    get_model_preset,
    is_known_provider,
)

def _load_repl_history() -> None:
    if readline is None:
        return
    HISTORY_PATH.parent.mkdir(parents=True, exist_ok=True)
    if HISTORY_PATH.exists():
        try:
            readline.read_history_file(str(HISTORY_PATH))
        except Exception:
            pass

def _save_repl_history() -> None:
    if readline is None:
        return
    try:
        readline.write_history_file(str(HISTORY_PATH))
    except Exception:
        pass

def _print_shell_result(result: Dict[str, Any]) -> None:
    ok = bool(result.get("ok", False))
    exit_code = result.get("return_code")
    command = str(result.get("command", "")).strip()
    stdout = str(result.get("stdout", ""))
    stderr = str(result.get("stderr", ""))
    error = str(result.get("error", ""))

    status_mark = "ok" if ok else "error"
    print(f"{COLOR_ASSISTANT}assistant>{COLOR_RESET} shell={status_mark} exit={exit_code} cmd={command}")

    if stdout:
        print(f"{COLOR_DIM}stdout:{COLOR_RESET}")
        print(stdout, end="" if stdout.endswith("\n") else "\n")

    if stderr:
        print(f"{COLOR_WARN}stderr:{COLOR_RESET}")
        print(stderr, end="" if stderr.endswith("\n") else "\n")

    if error and not stderr:
        print(f"{COLOR_ERROR}error:{COLOR_RESET} {error}")

    if not stdout and not stderr and not error:
        print(f"{COLOR_DIM}(no output){COLOR_RESET}")

    if bool(result.get("stdout_truncated", False)):
        print(f"{COLOR_WARN}hint:{COLOR_RESET} stdout truncated by safety limit")
    if bool(result.get("stderr_truncated", False)):
        print(f"{COLOR_WARN}hint:{COLOR_RESET} stderr truncated by safety limit")

    if isinstance(exit_code, int) and exit_code == 127:
        print(f"{COLOR_WARN}hint:{COLOR_RESET} command not found (exit 127). Check spelling or PATH.")
    elif isinstance(exit_code, int) and exit_code == 126:
        print(f"{COLOR_WARN}hint:{COLOR_RESET} command found but not executable (exit 126). Check permissions.")

def _chat_request_loop(
    *,
    host: str,
    port: int,
    user_id: str,
    session_id: str,
    message: str,
    stream: bool,
    requested_scopes: List[str],
    auto_approve: bool,
    show_reasoning: bool = False,
    echo_user: bool = True,
    session_grants: Optional[List[str]] = None,
) -> int:
    base = _base_url(host, port)
    request_grants = {str(s).strip().lower() for s in (session_grants or []) if str(s).strip()}
    if echo_user:
        cleaned_user = _clean_display_text(message)
        if cleaned_user:
            _print_chat_message("user", cleaned_user, COLOR_MAGENTA, dim_body=True)

    while True:
        payload: Dict[str, Any] = {
            "message": message,
            "session_id": session_id,
            "user_id": user_id,
            "stream": bool(stream),
            "metadata": {
                "requested_scopes": requested_scopes,
                "permission_grants": sorted(request_grants),
            },
        }

        if stream:
            response = _stream_ndjson(f"{base}/chat", payload, show_reasoning=show_reasoning)
        else:
            response = _request_json("POST", f"{base}/chat", payload)

        status = response.get("status", "ok")
        if status == "ok":
            if not stream:
                _print_chat_message("assistant", str(response.get("response", "")), COLOR_ASSISTANT)
            return 0
        if status == "blocked":
            _print_chat_message("assistant", str(response.get("response", "Action blocked.")), COLOR_ASSISTANT)
            return 2
        if status != "permission_required":
            print(json.dumps(response, ensure_ascii=True, indent=2))
            return 1

        permission = response.get("permission") or {}
        scope = str(permission.get("tool_name", "unknown_scope")).strip().lower()
        reason = str(permission.get("reason", "")).strip()
        command = str(permission.get("command", "")).strip() or None
        risk = str(permission.get("risk", "")).strip().lower() or None

        if auto_approve:
            if scope != "shell_command":
                request_grants.add(scope)
            if scope not in requested_scopes:
                requested_scopes.append(scope)
            if scope != "shell_command":
                continue

        decision = _resolve_permission_interactively(scope, reason, command=command, risk=risk)
        if decision == "cancel":
            print("Cancelled by user.")
            return 1
        if decision == "allow_once":
            request_grants.add(scope)
            if scope not in requested_scopes:
                requested_scopes.append(scope)
            continue
        if decision == "allow_always":
            if scope not in requested_scopes:
                requested_scopes.append(scope)
            _apply_permission_decision(base, user_id, scope, decision)
            continue
        if decision == "deny_always":
            _apply_permission_decision(base, user_id, scope, decision)
            print(f"Denied scope '{scope}'.")
            return 2

def _run_command_loop(
    *,
    host: str,
    port: int,
    user_id: str,
    session_id: str,
    command: str,
    timeout_seconds: Optional[int],
    session_grants: Optional[List[str]] = None,
) -> int:
    base = _base_url(host, port)
    grants_set = {str(s).strip().lower() for s in (session_grants or []) if str(s).strip()}
    request_grants = set(grants_set)

    print(f"{COLOR_USER}you>{COLOR_RESET} run {command}")

    while True:
        response = _request_json(
            "POST",
            f"{base}/tools/run-safe-command",
            {
                "user_id": user_id,
                "session_id": session_id,
                "command": command,
                "timeout_seconds": timeout_seconds,
                "permission_grants": sorted(request_grants),
            },
        )
        status = str(response.get("status", "ok"))
        if status == "ok":
            raw_result = response.get("result", {})
            if isinstance(raw_result, dict):
                _print_shell_result(raw_result)
            else:
                print(f"{COLOR_ASSISTANT}assistant>{COLOR_RESET} {json.dumps(raw_result, ensure_ascii=True, indent=2)}")
            return 0
        if status == "blocked":
            print(f"{COLOR_ERROR}assistant>{COLOR_RESET} {response.get('permission', {}).get('reason', 'Action blocked.')}")
            return 2

        permission = response.get("permission") or {}
        scope = str(permission.get("tool_name", "unknown_scope")).strip().lower()
        reason = str(permission.get("reason", "")).strip()
        command_in_prompt = str(permission.get("command", "")).strip() or command
        risk = str(permission.get("risk", "")).strip().lower() or None

        decision = _resolve_permission_interactively(scope, reason, command=command_in_prompt, risk=risk)
        if decision == "cancel":
            print("Cancelled by user.")
            return 1
        if decision in {"allow_once", "allow_always"}:
            request_grants.add(scope)
            continue
        if decision == "deny_always":
            _apply_permission_decision(base, user_id, scope, decision)
            print(f"Denied scope '{scope}'.")
            return 2

def cmd_chat(args: argparse.Namespace) -> int:
    return _chat_request_loop(
        host=args.host,
        port=args.port,
        user_id=args.user_id,
        session_id=args.session_id,
        message=args.message,
        stream=bool(args.stream),
        requested_scopes=list(args.scope or []),
        auto_approve=bool(args.auto_approve),
        show_reasoning=False,
        echo_user=True,
        session_grants=None,
    )

def cmd_run(args: argparse.Namespace) -> int:
    return _run_command_loop(
        host=args.host,
        port=args.port,
        user_id=args.user_id,
        session_id=args.session_id,
        command=args.command,
        timeout_seconds=args.timeout,
        session_grants=None,
    )

def _print_repl_help() -> None:
    print("JANUS REPL commands:")
    print("  Session")
    print("    /session <id>         Change session id")
    print("    /new                  New random session id")
    print("    /user <id>            Change user id")
    print("    /show                 Show current REPL state (JSON)")
    print("  Status & model")
    print("    /status               Runtime, Telegram, MCPs and paths overview")
    print("    /doctor               Quick health checks with fix hints")
    print("    /mcp                  MCP connector states")
    print("    /profile [use <n>]    List profiles / mark one active (then: janus restart)")
    print("    /model [name]         Show or switch the model (presets: pro, flash)")
    print(f"    /pro                  Switch model to {format_model_preset('pro')}")
    print(f"    /flash                Switch model to {format_model_preset('flash')}")
    print("  Permissions")
    print("    /grants               Show temporary grants of this session")
    print("    /scope add|rm <s>     Manage requested scopes")
    print("    /scope clear          Remove all requested scopes")
    print("    /auto on|off          Auto-approve non-shell permissions")
    print("  Display")
    print("    /stream on|off        Toggle streaming")
    print("    /thinking on|off      Toggle reasoning display")
    print("    /clear                Clear terminal")
    print("  /help · /exit")


def _switch_repl_model(*, host: str, port: int, user_id: str, provider: str, model: str, label: str) -> int:
    base = _base_url(host, port)
    response = _request_json(
        "POST",
        f"{base}/model",
        {
            "user_id": user_id,
            "provider": provider,
            "model": model,
        },
    )
    previous = response.get("previous", {}) if isinstance(response, dict) else {}
    previous_model = str(previous.get("model", "unknown"))
    print(f"provider={provider} model={model} ({label}) previous={previous_model} (applies next request)")
    return 0

def _build_prompt_session() -> Any:
    if PromptSession is None or ANSI is None or FileHistory is None or KeyBindings is None or not sys.stdin.isatty():
        return None
    HISTORY_PATH.parent.mkdir(parents=True, exist_ok=True)
    key_bindings = KeyBindings()

    @key_bindings.add("enter")
    def _(event: Any) -> None:
        event.current_buffer.validate_and_handle()

    @key_bindings.add("escape", "enter")
    def _(event: Any) -> None:
        event.current_buffer.insert_text("\n")

    return PromptSession(
        history=FileHistory(str(HISTORY_PATH)),
        multiline=True,
        prompt_continuation=ANSI(f"{COLOR_MAGENTA}│{COLOR_RESET} "),
        key_bindings=key_bindings,
    )

def _read_repl_message(prompt_session: Any) -> str:
    if prompt_session is not None and ANSI is not None:
        return str(prompt_session.prompt(ANSI(f"{COLOR_MAGENTA}╭─ user{COLOR_RESET}\n{COLOR_MAGENTA}│{COLOR_RESET} "))).strip()
    return input(f"{COLOR_MAGENTA}╭─ user{COLOR_RESET}\n{COLOR_MAGENTA}│{COLOR_RESET} ").strip()

def cmd_repl(args: argparse.Namespace) -> int:
    requested_scopes: List[str] = list(args.scope or [])
    stream = bool(args.stream)
    current_session_id = args.session_id
    current_user_id = args.user_id
    auto_approve = bool(args.auto_approve)
    show_reasoning = True
    session_grants: List[str] = []

    if not bool(getattr(args, "no_banner", False)):
        _print_repl_banner(
            host=args.host,
            port=args.port,
            session_id=current_session_id,
            stream=stream,
        )
    else:
        print("Janus REPL. Type /exit to quit.")
        print("Type /help to list commands.")

    _load_repl_history()
    prompt_session = _build_prompt_session()
    proactive_stop = _start_proactive_event_poller(
        host=args.host,
        port=args.port,
        user_id=current_user_id,
        session_id=current_session_id,
        interval_seconds=15,
    )

    def restart_proactive_poller() -> None:
        nonlocal proactive_stop
        proactive_stop.set()
        proactive_stop = _start_proactive_event_poller(
            host=args.host,
            port=args.port,
            user_id=current_user_id,
            session_id=current_session_id,
            interval_seconds=15,
        )

    while True:
        try:
            line = _read_repl_message(prompt_session)
        except EOFError:
            print()
            proactive_stop.set()
            return 0
        except KeyboardInterrupt:
            print()
            proactive_stop.set()
            _save_repl_history()
            return 130

        if not line:
            continue
        line = _clean_display_text(line)
        if not line:
            continue
        print(f"{COLOR_MAGENTA}╰─{COLOR_RESET}")
        if line == "/exit":
            proactive_stop.set()
            _save_repl_history()
            return 0
        if line == "/help":
            _print_repl_help()
            continue
        if line == "/clear":
            print("\n" * 40)
            continue
        if line == "/scope clear":
            requested_scopes = []
            print("scopes=[]")
            continue
        if line.startswith("/session "):
            current_session_id = line.split(" ", 1)[1].strip()
            session_grants = []
            restart_proactive_poller()
            print(f"session_id={current_session_id}")
            continue
        if line == "/new":
            current_session_id = _new_session_id()
            session_grants = []
            restart_proactive_poller()
            print(f"session_id={current_session_id}")
            continue
        if line == "/grants":
            print(f"session_grants={session_grants}")
            continue
        if line.startswith("/user "):
            current_user_id = line.split(" ", 1)[1].strip()
            restart_proactive_poller()
            print(f"user_id={current_user_id}")
            continue
        if line.startswith("/auto "):
            value = line.split(" ", 1)[1].strip().lower()
            auto_approve = value in {"on", "true", "1", "yes"}
            print(f"auto_approve={auto_approve}")
            continue
        if line.startswith("/thinking "):
            value = line.split(" ", 1)[1].strip().lower()
            show_reasoning = value in {"on", "true", "1", "yes"}
            print(f"thinking={show_reasoning}")
            continue
        if line == "/doctor":
            cmd_doctor(args)
            continue
        if line == "/status":
            from .status import cmd_status

            cmd_status(args)
            continue
        if line == "/mcp":
            from .mcp import cmd_mcp_status

            cmd_mcp_status(args)
            continue
        if line == "/profile" or line.startswith("/profile "):
            from .profile import cmd_profile_list, cmd_profile_use

            parts = line.split()
            if len(parts) >= 3 and parts[1] == "use":
                ns = argparse.Namespace(name=parts[2])
                cmd_profile_use(ns)
                print(
                    "note: the running runtime keeps its current home; "
                    "apply the switch with: janus restart"
                )
            else:
                cmd_profile_list(args)
            continue
        if line == "/model" or line.startswith("/model "):
            parts = line.split(" ", 1)
            target = parts[1].strip() if len(parts) > 1 else ""
            if not target:
                try:
                    health = _request_json("GET", f"{_base_url(args.host, args.port)}/health")
                except RuntimeError as exc:
                    print(f"error: {exc}")
                    continue
                print(f"provider={health.get('provider', '?')} model={health.get('model', '?')}")
                available = ", ".join(m for spec in PROVIDERS.values() for m in spec["models"])
                providers = ", ".join(PROVIDERS)
                print("usage: /model pro | /model flash | /model <provider> [model] | /model <name>")
                print(f"       providers: {providers}")
                print(f"       models: {available}")
                continue
            if target in {"pro", "flash"}:
                preset = get_model_preset(target)
                provider, model = preset["provider"], preset["model"]
            else:
                tokens = target.split()
                if is_known_provider(tokens[0]):
                    # `/model codex` or `/model codex gpt-5.4` — explicit provider
                    # avoids ambiguity when model names overlap across providers.
                    provider = tokens[0].lower()
                    model = tokens[1] if len(tokens) > 1 else PROVIDERS[provider]["default_model"]
                else:
                    model = tokens[0]
                    provider = next(
                        (key for key, spec in PROVIDERS.items() if model in spec["models"]),
                        "",
                    )
            try:
                payload = {"user_id": current_user_id, "model": model}
                if provider:
                    payload["provider"] = provider
                response = _request_json("POST", f"{_base_url(args.host, args.port)}/model", payload)
                print(
                    f"model={response.get('model', model)} "
                    f"provider={response.get('provider', provider or '?')} (applies next request)"
                )
            except RuntimeError as exc:
                print(f"error: {exc}")
            continue
        if line == "/pro":
            preset = get_model_preset("pro")
            _switch_repl_model(
                host=args.host,
                port=args.port,
                user_id=current_user_id,
                provider=preset["provider"],
                model=preset["model"],
                label=preset["label"],
            )
            continue
        if line == "/flash":
            preset = get_model_preset("flash")
            _switch_repl_model(
                host=args.host,
                port=args.port,
                user_id=current_user_id,
                provider=preset["provider"],
                model=preset["model"],
                label=preset["label"],
            )
            continue
        if line.startswith("/stream "):
            value = line.split(" ", 1)[1].strip().lower()
            stream = value in {"on", "true", "1", "yes"}
            print(f"stream={stream}")
            continue
        if line.startswith("/scope add "):
            scope = line.split(" ", 2)[2].strip()
            if scope and scope not in requested_scopes:
                requested_scopes.append(scope)
            print(f"scopes={requested_scopes}")
            continue
        if line.startswith("/scope rm "):
            scope = line.split(" ", 2)[2].strip()
            requested_scopes = [s for s in requested_scopes if s != scope]
            print(f"scopes={requested_scopes}")
            continue
        if line == "/show":
            print(
                json.dumps(
                    {
                        "host": args.host,
                        "port": args.port,
                        "user_id": current_user_id,
                        "session_id": current_session_id,
                        "stream": stream,
                        "scopes": requested_scopes,
                        "auto_approve": auto_approve,
                        "thinking": show_reasoning,
                        "session_grants": session_grants,
                    },
                    ensure_ascii=True,
                    indent=2,
                )
            )
            continue

        code = _chat_request_loop(
            host=args.host,
            port=args.port,
            user_id=current_user_id,
            session_id=current_session_id,
            message=line,
            stream=stream,
            requested_scopes=requested_scopes,
            auto_approve=auto_approve,
            show_reasoning=show_reasoning,
            echo_user=False,
            session_grants=session_grants,
        )
        if code not in {0, 2}:
            print(f"[warning] request finished with code={code}")
