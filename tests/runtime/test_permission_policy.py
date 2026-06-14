import json
from pathlib import Path

from janus.runtime.permissions import PermissionStore, load_default_policies


def test_load_default_policies_merges_packaged_defaults() -> None:
    policy_path = (
        Path(__file__).resolve().parents[2]
        / "src" / "janus" / "_defaults" / "config" / "permission_policy.json"
    )
    loaded = load_default_policies(policy_path)
    assert loaded["shell_command"] == "ask_every_time"
    assert loaded["system_info"] == "allow_always"


def test_permission_store_prefers_db_over_defaults(tmp_path: Path) -> None:
    policy_file = tmp_path / "policy.json"
    policy_file.write_text(
        json.dumps({"defaults": {"shell_command": "deny_always"}}, ensure_ascii=True),
        encoding="utf-8",
    )
    defaults = load_default_policies(policy_file)
    store = PermissionStore(tmp_path / "perm.db", default_policies=defaults)

    assert store.get_decision("u1", "shell_command") == "deny_always"

    store.set_decision("u1", "shell_command", "allow_always")
    assert store.get_decision("u1", "shell_command") == "allow_always"
