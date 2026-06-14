from __future__ import annotations

import shlex
from typing import Literal

RiskLevel = Literal["low", "medium", "high"]


def classify_shell_risk(command: str) -> RiskLevel:
    try:
        tokens = shlex.split(command)
    except Exception:
        return "medium"

    if not tokens:
        return "medium"

    cmd = tokens[0].lower()

    high_cmds = {"rm", "dd", "mkfs", "fdisk", "parted", "shutdown", "reboot", "poweroff"}
    medium_cmds = {"cp", "mv", "rsync", "chmod", "chown", "truncate", "sed", "perl", "python", "bash", "sh"}
    low_cmds = {"pwd", "ls", "cat", "head", "tail", "whoami", "date", "uname", "nvidia-smi", "git"}

    if cmd in high_cmds:
        return "high"
    if cmd in medium_cmds:
        return "medium"
    if cmd in low_cmds:
        if cmd == "git" and any(t in {"reset", "clean", "push"} for t in tokens[1:]):
            return "high"
        return "low"
    return "medium"


def build_shell_permission_reason(command: str) -> str:
    risk = classify_shell_risk(command)
    return (
        "Shell command execution requires explicit approval for this command. "
        f"Risk: {risk}. Command: {command}"
    )
