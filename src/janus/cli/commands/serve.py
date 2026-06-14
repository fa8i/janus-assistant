"""Runtime lifecycle: `janus serve [--background]`, `janus stop`, `janus restart`.

The running runtime writes its PID to ``<data>/runtime.pid`` (per profile, so
several profiles can run side by side). ``janus stop`` terminates the whole
process group — runtime *and* the Telegram bridge it spawned.
"""

import argparse
import os
import signal
import subprocess
import sys
import time
from pathlib import Path
from typing import Optional

from janus import paths
from janus.i18n import t


# ---------------------------------------------------------------------------
# PID helpers
# ---------------------------------------------------------------------------

def pid_file() -> Path:
    return paths.data_dir() / "runtime.pid"


def _pid_alive(pid: int) -> bool:
    try:
        os.kill(pid, 0)
        return True
    except (ProcessLookupError, PermissionError):
        return False


def _pid_is_janus(pid: int) -> bool:
    """Best-effort check that the PID belongs to a Janus runtime/serve."""
    try:
        cmdline = Path(f"/proc/{pid}/cmdline").read_bytes().replace(b"\0", b" ").decode()
        return "janus" in cmdline
    except OSError:
        # /proc unavailable (e.g. macOS): trust the pidfile.
        return True


def runtime_pid() -> Optional[int]:
    """PID of this profile's running runtime, or None. Cleans stale files."""
    path = pid_file()
    try:
        pid = int(path.read_text(encoding="utf-8").strip())
    except (OSError, ValueError):
        return None
    if _pid_alive(pid) and _pid_is_janus(pid):
        return pid
    try:
        path.unlink()
    except OSError:
        pass
    return None


def _write_pid_file() -> None:
    path = pid_file()
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(str(os.getpid()), encoding="utf-8")


def _remove_pid_file() -> None:
    try:
        if pid_file().read_text(encoding="utf-8").strip() == str(os.getpid()):
            pid_file().unlink()
    except OSError:
        pass


# ---------------------------------------------------------------------------
# Start
# ---------------------------------------------------------------------------

def _telegram_configured() -> bool:
    if os.getenv("AGENT_TELEGRAM_ENABLED", "true").lower() == "false":
        return False
    return bool(os.getenv("TELEGRAM_BOT_TOKEN") or os.getenv("TELEGRAM_API_KEY"))


def start_background() -> Optional[int]:
    """Start `janus serve` detached. Returns the new PID, or None if running."""
    existing = runtime_pid()
    if existing is not None:
        print(t("Runtime already running (pid {p}).", "El runtime ya está en marcha (pid {p}).", p=existing))
        return None
    log_path = paths.logs_dir() / "runtime.log"
    log_file = open(log_path, "ab")
    env = dict(os.environ, JANUS_HOME=str(paths.janus_home()))
    proc = subprocess.Popen(
        [sys.executable, "-m", "janus", "serve"],
        cwd=str(paths.janus_home()),
        stdout=log_file,
        stderr=subprocess.STDOUT,
        start_new_session=True,
        env=env,
    )
    print(t(
        "Runtime starting in background (pid {pid}); logs: {log}",
        "Runtime arrancando en segundo plano (pid {pid}); logs: {log}",
        pid=proc.pid, log=str(log_path),
    ))
    print(t("Stop it with: janus stop", "Páralo con: janus stop"))
    return proc.pid


def cmd_serve(args: argparse.Namespace) -> int:
    if getattr(args, "background", False):
        return 0 if start_background() is not None else 1

    existing = runtime_pid()
    if existing is not None:
        print(t(
            "Runtime already running (pid {p}). Stop it first with: janus stop",
            "El runtime ya está en marcha (pid {p}). Páralo antes con: janus stop", p=existing,
        ))
        return 1

    try:
        import uvicorn
    except ImportError:
        print("uvicorn is not installed. Run: pip install -e '.[all]'", file=sys.stderr)
        return 1

    host = args.host or os.getenv("AGENT_RUNTIME_HOST", "127.0.0.1")
    port = int(args.port or os.getenv("AGENT_RUNTIME_PORT", "8787"))

    bot_proc = None
    _write_pid_file()
    try:
        if not getattr(args, "no_telegram", False) and _telegram_configured():
            print(t("Starting Telegram bridge...", "Arrancando puente de Telegram..."))
            bot_proc = subprocess.Popen(
                [sys.executable, "-m", "janus.telegram"],
                cwd=str(paths.janus_home()),
            )
        elif not getattr(args, "no_telegram", False):
            print(t(
                "Telegram bridge disabled or not configured; starting runtime only.",
                "Puente de Telegram deshabilitado o sin configurar; arrancando solo el runtime.",
            ))

        print(t("JANUS runtime listening on {h}:{p}", "Runtime de JANUS escuchando en {h}:{p}", h=host, p=port))
        print(t("(foreground: Ctrl+C to stop · background mode: janus serve --background)",
                "(primer plano: Ctrl+C para parar · segundo plano: janus serve --background)"))
        uvicorn.run("janus.runtime.main:app", host=host, port=port, access_log=False)
    finally:
        if bot_proc is not None:
            bot_proc.terminate()
            try:
                bot_proc.wait(timeout=5)
            except Exception:
                bot_proc.kill()
        _remove_pid_file()
    return 0


# ---------------------------------------------------------------------------
# Stop / restart
# ---------------------------------------------------------------------------

def cmd_stop(args: argparse.Namespace) -> int:
    pid = runtime_pid()
    if pid is None:
        print(t(
            "No runtime is running for this profile ({h}).",
            "No hay ningún runtime en marcha para este perfil ({h}).", h=str(paths.janus_home()),
        ))
        print(t("If something still holds the port, check: janus status",
                "Si algo sigue ocupando el puerto, mira: janus status"))
        return 1

    # Terminate the whole process group: runtime + Telegram bridge.
    try:
        target = os.getpgid(pid)
        os.killpg(target, signal.SIGTERM)
    except (ProcessLookupError, PermissionError, OSError):
        try:
            os.kill(pid, signal.SIGTERM)
        except ProcessLookupError:
            pass

    deadline = time.monotonic() + 10
    while time.monotonic() < deadline:
        if not _pid_alive(pid):
            print(t("Runtime stopped (pid {p}).", "Runtime parado (pid {p}).", p=pid))
            return 0
        time.sleep(0.3)

    try:
        os.killpg(os.getpgid(pid), signal.SIGKILL)
    except Exception:
        try:
            os.kill(pid, signal.SIGKILL)
        except ProcessLookupError:
            pass
    print(t("Runtime did not exit gracefully; killed (pid {p}).",
            "El runtime no salió limpiamente; forzado (pid {p}).", p=pid))
    return 0


def cmd_restart(args: argparse.Namespace) -> int:
    if runtime_pid() is not None:
        code = cmd_stop(args)
        if code != 0:
            return code
    return 0 if start_background() is not None else 1


def cmd_bot(args: argparse.Namespace) -> int:
    try:
        from janus.telegram.bot import main as bot_main
    except ImportError as exc:
        print(
            t(
                "Telegram dependencies missing ({err}). Install them with: pip install 'janus-assistant[telegram]'",
                "Faltan dependencias de Telegram ({err}). Instálalas con: pip install 'janus-assistant[telegram]'",
                err=str(exc),
            ),
            file=sys.stderr,
        )
        return 1
    return int(bot_main() or 0)
