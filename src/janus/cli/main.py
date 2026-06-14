#!/usr/bin/env python3
import argparse
import sys

from janus.cli.commands.chat import cmd_chat, cmd_repl, cmd_run
from janus.cli.commands.mcp import (
    cmd_mcp_add,
    cmd_mcp_doctor,
    cmd_mcp_info,
    cmd_mcp_install,
    cmd_mcp_list,
    cmd_mcp_remove,
    cmd_mcp_setup,
    cmd_mcp_status,
    cmd_mcp_test,
    cmd_mcp_toggle,
    cmd_mcp_uninstall,
)
from janus.cli.commands.memory import cmd_memory_conversations, cmd_memory_delete, cmd_memory_history
from janus.cli.commands.onboard import cmd_onboard
from janus.cli.commands.scheduled import (
    cmd_events_list,
    cmd_scheduled_cancel,
    cmd_scheduled_create,
    cmd_scheduled_list,
    cmd_scheduled_run_now,
    cmd_scheduled_runs,
    cmd_scheduled_update,
)
from janus.cli.commands.system import (
    cmd_audit_list,
    cmd_config_reset,
    cmd_config_set,
    cmd_config_show,
    cmd_doctor,
    cmd_model_flash,
    cmd_model_pro,
    cmd_permissions_list,
    cmd_permissions_policy,
    cmd_permissions_set,
    cmd_setup,
)
from janus.cli.commands.profile import (
    cmd_profile_create,
    cmd_profile_list,
    cmd_profile_remove,
    cmd_profile_show,
    cmd_profile_use,
)
from janus.cli.commands.serve import cmd_bot, cmd_restart, cmd_serve, cmd_stop
from janus.cli.commands.status import cmd_status, cmd_welcome
from janus.cli.commands.telegram import cmd_telegram_doctor
from janus.cli.config import _load_config
from janus.cli.tui import cmd_tui
from janus.runtime.model_defaults import format_model_preset

EXAMPLES = """examples:
  janus onboard                      first-run guided setup
  janus status                       runtime, model, Telegram and MCP overview
  janus chat "summarize my notes"    one-shot message
  janus repl                         interactive chat (banner, streaming, /commands)
  janus serve                        start the runtime in the foreground
  janus mcp status                   MCP catalog with install/config state
  janus telegram doctor              check the Telegram bridge end to end
"""


def build_parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(
        prog="janus",
        description="JANUS — your personal AI assistant (runtime, CLI and Telegram bridge)",
        epilog=EXAMPLES,
        formatter_class=argparse.RawDescriptionHelpFormatter,
    )
    parser.add_argument("--host", default=None, help="Runtime host")
    parser.add_argument("--port", type=int, default=None, help="Runtime port")

    sub = parser.add_subparsers(dest="command", required=False)
    parser.set_defaults(func=cmd_welcome)

    chat = sub.add_parser("chat", help="Send a chat message")
    chat.add_argument("message", help="User message")
    chat.add_argument("--session-id", default=None)
    chat.add_argument("--user-id", default=None)
    chat_stream = chat.add_mutually_exclusive_group()
    chat_stream.add_argument("--stream", action="store_true")
    chat_stream.add_argument("--no-stream", action="store_true")
    chat.set_defaults(stream=None, no_stream=False)
    chat.add_argument("--scope", action="append", default=[], help="Requested permission scope")
    chat.add_argument("--auto-approve", action="store_true", help="Auto-approve required scopes once")
    chat.set_defaults(func=cmd_chat)

    run_cmd = sub.add_parser("run", help="Run a shell command directly (with approval)")
    run_cmd.add_argument("command", help="Command to run, e.g. 'pwd' or 'nvidia-smi'")
    run_cmd.add_argument("--session-id", default=None)
    run_cmd.add_argument("--user-id", default=None)
    run_cmd.add_argument("--timeout", type=int, default=None, help="Command timeout in seconds (1-60)")
    run_cmd.set_defaults(func=cmd_run)

    repl = sub.add_parser("repl", help="Start interactive chat shell")
    repl.add_argument("--session-id", default=None)
    repl.add_argument("--user-id", default=None)
    repl_stream = repl.add_mutually_exclusive_group()
    repl_stream.add_argument("--stream", action="store_true")
    repl_stream.add_argument("--no-stream", action="store_true")
    repl.set_defaults(stream=None, no_stream=False)
    repl.add_argument("--scope", action="append", default=[])
    repl.add_argument("--auto-approve", action="store_true")
    repl.add_argument("--no-banner", action="store_true", help="Start REPL without the JANUS banner")
    repl.set_defaults(func=cmd_repl)

    tui = sub.add_parser("tui", help="Start experimental terminal UI")
    tui.add_argument("--session-id", default=None)
    tui.add_argument("--user-id", default=None)
    tui_stream = tui.add_mutually_exclusive_group()
    tui_stream.add_argument("--stream", action="store_true")
    tui_stream.add_argument("--no-stream", action="store_true")
    tui.set_defaults(stream=None, no_stream=False)
    tui.add_argument("--scope", action="append", default=[])
    tui.set_defaults(func=cmd_tui)

    doctor = sub.add_parser("doctor", help="Check runtime health with fix suggestions")
    doctor.set_defaults(func=cmd_doctor)

    status = sub.add_parser(
        "status", help="Overview: runtime, model, Telegram, MCPs and paths"
    )
    status.set_defaults(func=cmd_status)

    serve = sub.add_parser(
        "serve", help="Start the runtime (+ Telegram bot when configured)"
    )
    serve.add_argument("--background", "-b", action="store_true",
                       help="Detach and keep running (logs in <data>/logs/runtime.log)")
    serve.add_argument("--no-telegram", action="store_true", help="Do not start the Telegram bridge")
    serve.set_defaults(func=cmd_serve)

    stop = sub.add_parser("stop", help="Stop this profile's runtime (and its Telegram bot)")
    stop.set_defaults(func=cmd_stop)

    restart = sub.add_parser("restart", help="Stop and start again in the background")
    restart.set_defaults(func=cmd_restart)

    bot = sub.add_parser("bot", help="Start only the Telegram bridge")
    bot.set_defaults(func=cmd_bot)

    telegram = sub.add_parser("telegram", help="Telegram bridge utilities")
    telegram_sub = telegram.add_subparsers(dest="telegram_cmd", required=True)
    telegram_doctor = telegram_sub.add_parser("doctor", help="Check token, allowed user, runtime and voice")
    telegram_doctor.set_defaults(func=cmd_telegram_doctor)

    profile = sub.add_parser(
        "profile", help="Isolated config homes: personal, clean test, end-user"
    )
    profile_sub = profile.add_subparsers(dest="profile_cmd", required=True)

    profile_list = profile_sub.add_parser("list", help="List profiles and the active home")
    profile_list.set_defaults(func=cmd_profile_list)

    profile_create = profile_sub.add_parser("create", help="Create a pristine profile home")
    profile_create.add_argument("name")
    profile_create.add_argument("--path", default=None, help="Custom home directory")
    profile_create.add_argument("--use", action="store_true", help="Activate it right away")
    profile_create.set_defaults(func=cmd_profile_create)

    profile_use = profile_sub.add_parser("use", help="Activate a profile ('none' to deactivate)")
    profile_use.add_argument("name")
    profile_use.set_defaults(func=cmd_profile_use)

    profile_show = profile_sub.add_parser("show", help="Active profile, home and config state")
    profile_show.set_defaults(func=cmd_profile_show)

    profile_remove = profile_sub.add_parser(
        "remove", help="Unregister a profile (keeps data unless --delete-data)"
    )
    profile_remove.add_argument("name")
    profile_remove.add_argument(
        "--delete-data", action="store_true",
        help="Also delete the profile's home directory (asks for typed confirmation)",
    )
    profile_remove.set_defaults(func=cmd_profile_remove)

    pro = sub.add_parser("pro", help=f"Switch runtime model to {format_model_preset('pro')}")
    pro.add_argument("--user-id", default=None)
    pro.set_defaults(func=cmd_model_pro)

    flash = sub.add_parser("flash", help=f"Switch runtime model to {format_model_preset('flash')}")
    flash.add_argument("--user-id", default=None)
    flash.set_defaults(func=cmd_model_flash)

    setup = sub.add_parser("setup", help="Configure local CLI defaults (host, port, user)")
    setup.set_defaults(func=cmd_setup)

    onboard = sub.add_parser(
        "onboard",
        help="Guided setup: profile, provider, Telegram, MCPs, runtime — resumable",
    )
    onboard.add_argument(
        "--profile", default=None,
        help="Use (or create) this profile instead of asking",
    )
    onboard.add_argument(
        "--fresh", action="store_true",
        help="Create a pristine profile without inheriting any existing config",
    )
    onboard.add_argument(
        "--mode", choices=["local", "headless", "auto"], default="auto",
        help="Environment: local desktop (browser) or VPS/headless (copyable links)",
    )
    onboard.set_defaults(func=cmd_onboard)

    perms = sub.add_parser("permissions", help="Manage permission decisions")
    perms_sub = perms.add_subparsers(dest="permissions_cmd", required=True)

    perms_list = perms_sub.add_parser("list")
    perms_list.add_argument("--user-id", default=None)
    perms_list.set_defaults(func=cmd_permissions_list)

    perms_policy = perms_sub.add_parser("policy")
    perms_policy.set_defaults(func=cmd_permissions_policy)

    perms_set = perms_sub.add_parser("set")
    perms_set.add_argument("--user-id", default=None)
    perms_set.add_argument("--tool-name", required=True)
    perms_set.add_argument("--decision", required=True, choices=["allow_once", "allow_always", "deny_always"])
    perms_set.set_defaults(func=cmd_permissions_set)

    scheduled = sub.add_parser("scheduled", help="Manage scheduled intents and automation runs")
    sched_sub = scheduled.add_subparsers(dest="scheduled_cmd", required=True)

    sched_create = sched_sub.add_parser("create")
    sched_create.add_argument("--user-id", default=None)
    sched_create.add_argument("--session-id", default=None)
    sched_create.add_argument("--title", required=True)
    sched_create.add_argument("--instruction", required=True)
    sched_create.add_argument("--trigger-at-iso-utc", required=True)
    sched_create.add_argument("--delivery-mode", default="notify_and_inbox", choices=["notify", "inbox", "notify_and_inbox", "live_or_inbox", "silent"])
    sched_create.add_argument("--execution-mode", default="agent_instruction", choices=["agent_instruction", "notify_only"])
    sched_create.add_argument("--recurrence-type", default="none", choices=["none", "daily", "weekly", "interval_minutes"])
    sched_create.add_argument("--interval-minutes", type=int, default=0)
    sched_create.add_argument("--scope", action="append", default=[])
    sched_create.set_defaults(func=cmd_scheduled_create)

    sched_list = sched_sub.add_parser("list")
    sched_list.add_argument("--user-id", default=None)
    sched_list.add_argument("--status", default="active")
    sched_list.add_argument("--limit", type=int, default=50)
    sched_list.add_argument("--json", action="store_true")
    sched_list.set_defaults(func=cmd_scheduled_list)

    sched_update = sched_sub.add_parser("update")
    sched_update.add_argument("scheduled_intent_id", type=int)
    sched_update.add_argument("--user-id", default=None)
    sched_update.add_argument("--session-id", default=None)
    sched_update.add_argument("--title", default=None)
    sched_update.add_argument("--instruction", default=None)
    sched_update.add_argument("--trigger-at-iso-utc", default=None)
    sched_update.add_argument("--delivery-mode", default=None, choices=["notify", "inbox", "notify_and_inbox", "live_or_inbox", "silent"])
    sched_update.add_argument("--execution-mode", default=None, choices=["agent_instruction", "notify_only"])
    sched_update.add_argument("--recurrence-type", default=None, choices=["none", "daily", "weekly", "interval_minutes"])
    sched_update.add_argument("--interval-minutes", type=int, default=None)
    sched_update.add_argument("--scope", action="append", default=None)
    sched_update.set_defaults(func=cmd_scheduled_update)

    sched_cancel = sched_sub.add_parser("cancel")
    sched_cancel.add_argument("--user-id", default=None)
    sched_cancel.add_argument("--scheduled-intent-id", required=True, type=int)
    sched_cancel.set_defaults(func=cmd_scheduled_cancel)

    sched_run_now = sched_sub.add_parser("run-now")
    sched_run_now.add_argument("scheduled_intent_id", type=int)
    sched_run_now.add_argument("--user-id", default=None)
    sched_run_now.add_argument("--request-id", default="")
    sched_run_now.set_defaults(func=cmd_scheduled_run_now)

    sched_runs = sched_sub.add_parser("runs")
    sched_runs.add_argument("--user-id", default=None)
    sched_runs.add_argument("--status", default="all")
    sched_runs.add_argument("--limit", type=int, default=50)
    sched_runs.add_argument("--json", action="store_true")
    sched_runs.set_defaults(func=cmd_scheduled_runs)

    events = sub.add_parser("events", help="Inspect proactive conversation events")
    events_sub = events.add_subparsers(dest="events_cmd", required=True)
    events_list = events_sub.add_parser("list")
    events_list.add_argument("--user-id", default=None)
    events_list.add_argument("--session-id", default="")
    events_list.add_argument("--status", default="pending")
    events_list.add_argument("--limit", type=int, default=20)
    events_list.add_argument("--json", action="store_true")
    events_list.set_defaults(func=cmd_events_list)

    mcp = sub.add_parser(
        "mcp",
        help="Manage MCP connectors (status, install, test, add, enable/disable)",
    )
    mcp_sub = mcp.add_subparsers(dest="mcp_cmd", required=True)

    mcp_status = mcp_sub.add_parser("status", help="Catalog + registered connectors by category")
    mcp_status.add_argument("-v", "--verbose", action="store_true", help="Show descriptions and auth details")
    mcp_status.set_defaults(func=cmd_mcp_status)

    mcp_doctor = mcp_sub.add_parser("doctor", help="Status + live tools/list probe of enabled connectors")
    mcp_doctor.add_argument("-v", "--verbose", action="store_true")
    mcp_doctor.set_defaults(func=cmd_mcp_doctor)

    mcp_info = mcp_sub.add_parser("info", help="Everything about one connector: env vars, auth, install")
    mcp_info.add_argument("connector_id")
    mcp_info.set_defaults(func=cmd_mcp_info)

    mcp_list = mcp_sub.add_parser("list", help="Same as status; --json for raw connector records")
    mcp_list.add_argument("--json", action="store_true")
    mcp_list.set_defaults(func=cmd_mcp_list)

    mcp_setup = mcp_sub.add_parser(
        "setup",
        help="Guided setup for one connector (credentials, install, auth) — same flow as onboarding",
    )
    mcp_setup.add_argument("connector_id")
    mcp_setup.add_argument("--mode", choices=["local", "headless", "auto"], default="auto")
    mcp_setup.set_defaults(func=cmd_mcp_setup)

    mcp_install = mcp_sub.add_parser("install", help="Install a catalog connector's package (isolated npm/pip)")
    mcp_install.add_argument("connector_id")
    mcp_install.set_defaults(func=cmd_mcp_install)

    mcp_test = mcp_sub.add_parser("test", help="Probe a connector with tools/list (works while disabled)")
    mcp_test.add_argument("connector_id")
    mcp_test.add_argument("--force", action="store_true",
                          help="Probe even with pending credentials/auth (may hang until timeout)")
    mcp_test.set_defaults(func=cmd_mcp_test)

    mcp_enable = mcp_sub.add_parser("enable")
    mcp_enable.add_argument("connector_id")
    mcp_enable.set_defaults(func=lambda a: cmd_mcp_toggle(a, "enable"))

    mcp_disable = mcp_sub.add_parser("disable")
    mcp_disable.add_argument("connector_id")
    mcp_disable.set_defaults(func=lambda a: cmd_mcp_toggle(a, "disable"))

    mcp_add = mcp_sub.add_parser(
        "add", help="Register a connector; catalog ids (e.g. brave-search) need no flags"
    )
    mcp_add.add_argument("connector_id")
    mcp_add.add_argument("--kind", default=None, choices=["stdio", "sse"])
    mcp_add.add_argument("--description", default=None)
    mcp_add.add_argument("--config-json", default="")
    mcp_add.add_argument("--disabled", action="store_true", help="Register without enabling")
    mcp_add.set_defaults(func=cmd_mcp_add)

    mcp_remove = mcp_sub.add_parser("remove", help="Unregister a connector (keeps installed files)")
    mcp_remove.add_argument("connector_id")
    mcp_remove.set_defaults(func=cmd_mcp_remove)

    mcp_uninstall = mcp_sub.add_parser(
        "uninstall", help="Unregister + delete the isolated install (credentials listed, not deleted)"
    )
    mcp_uninstall.add_argument("connector_id")
    mcp_uninstall.add_argument("--yes", action="store_true", help="Skip confirmation")
    mcp_uninstall.set_defaults(func=cmd_mcp_uninstall)

    audit = sub.add_parser("audit", help="Read audit events")
    audit_sub = audit.add_subparsers(dest="audit_cmd", required=True)
    audit_list = audit_sub.add_parser("list")
    audit_list.add_argument("--user-id")
    audit_list.add_argument("--limit", type=int, default=50)
    audit_list.set_defaults(func=cmd_audit_list)

    memory = sub.add_parser("memory", help="Inspect conversation memory")
    mem_sub = memory.add_subparsers(dest="memory_cmd", required=True)

    mem_conversations = mem_sub.add_parser("conversations")
    mem_conversations.add_argument("--user-id", default=None)
    mem_conversations.add_argument("--limit", type=int, default=100)
    mem_conversations.add_argument("--offset", type=int, default=0)
    mem_conversations.set_defaults(func=cmd_memory_conversations)

    mem_history = mem_sub.add_parser("history")
    mem_history.add_argument("--user-id", default=None)
    mem_history.add_argument("--session-id", default=None)
    mem_history.set_defaults(func=cmd_memory_history)

    mem_delete = mem_sub.add_parser("delete")
    mem_delete.add_argument("--user-id", default=None)
    mem_delete.add_argument("--session-id", default=None)
    mem_delete.set_defaults(func=cmd_memory_delete)

    config = sub.add_parser("config", help="Manage local CLI config")
    cfg_sub = config.add_subparsers(dest="config_cmd", required=True)

    cfg_show = cfg_sub.add_parser("show")
    cfg_show.set_defaults(func=cmd_config_show)

    cfg_set = cfg_sub.add_parser("set")
    cfg_set.add_argument("--host")
    cfg_set.add_argument("--port", type=int)
    cfg_set.add_argument("--user-id")
    cfg_set.add_argument("--session-id")
    stream_group = cfg_set.add_mutually_exclusive_group()
    stream_group.add_argument("--stream", action="store_true")
    stream_group.add_argument("--no-stream", action="store_true")
    group = cfg_set.add_mutually_exclusive_group()
    group.add_argument("--auto-approve", action="store_true")
    group.add_argument("--no-auto-approve", action="store_true")
    cfg_set.add_argument("--default-scope", action="append", default=[])
    cfg_set.add_argument("--lang", choices=["en", "es", "auto"], help="UI language (auto = system locale)")
    cfg_set.set_defaults(func=cmd_config_set)

    cfg_reset = cfg_sub.add_parser("reset")
    cfg_reset.set_defaults(func=cmd_config_reset)

    return parser

def _apply_config_defaults(args: argparse.Namespace) -> argparse.Namespace:
    import os

    cfg = _load_config()
    # The active profile's .env (loaded in main()) may pin its own host/port,
    # so several profiles can run side by side without colliding.
    if getattr(args, "host", None) is None:
        args.host = os.getenv("AGENT_RUNTIME_HOST") or cfg.get("host", "127.0.0.1")
    if getattr(args, "port", None) is None:
        args.port = int(os.getenv("AGENT_RUNTIME_PORT") or cfg.get("port", 8787))

    if hasattr(args, "user_id") and getattr(args, "user_id") is None:
        args.user_id = cfg.get("user_id", "cli_user")
    if hasattr(args, "session_id") and getattr(args, "session_id") is None:
        args.session_id = cfg.get("session_id", "cli_session")

    if hasattr(args, "scope") and not getattr(args, "scope"):
        args.scope = list(cfg.get("default_scopes", []))

    if hasattr(args, "stream"):
        if getattr(args, "no_stream", False):
            args.stream = False
        elif getattr(args, "stream", None) is None:
            args.stream = bool(cfg.get("stream", True))
        else:
            args.stream = bool(getattr(args, "stream"))

    if hasattr(args, "auto_approve") and not bool(getattr(args, "auto_approve")):
        args.auto_approve = bool(cfg.get("auto_approve", False))

    return args

def main() -> int:
    from dotenv import load_dotenv

    from janus import paths
    from janus.i18n import set_lang

    # Make .env credentials visible to doctor/status/MCP checks.
    env_file = paths.env_file()
    if env_file.exists():
        load_dotenv(dotenv_path=str(env_file), override=False)

    cfg = _load_config()
    set_lang(str(cfg.get("lang", "")) or None)
    parser = build_parser()
    args = parser.parse_args()
    args = _apply_config_defaults(args)
    try:
        return int(args.func(args))
    except KeyboardInterrupt:
        print()
        return 130
    except RuntimeError as exc:
        print(f"error: {exc}", file=sys.stderr)
        return 1


def entrypoint() -> None:
    """Console-script entry point for the `janus` / `assistant` commands."""
    raise SystemExit(main())


if __name__ == "__main__":
    entrypoint()
