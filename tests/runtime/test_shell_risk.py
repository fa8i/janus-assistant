


from janus.runtime.shell_risk import build_shell_permission_reason, classify_shell_risk  # noqa: E402


def test_classify_shell_risk_levels() -> None:
    assert classify_shell_risk("pwd") == "low"
    assert classify_shell_risk("cp -r a b") == "medium"
    assert classify_shell_risk("rm -rf /tmp/x") == "high"


def test_permission_reason_contains_risk_and_command() -> None:
    command = "cp -r src dst"
    reason = build_shell_permission_reason(command)
    assert "Risk: medium" in reason
    assert command in reason
