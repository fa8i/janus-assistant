


from janus.cli.commands import chat as chat_commands  # noqa: E402


def test_run_command_loop_permission_then_success(monkeypatch, capsys) -> None:
    responses = [
        {
            "status": "permission_required",
            "permission": {
                "tool_name": "shell_command",
                "reason": "approval needed",
                "command": "pwd",
                "risk": "low",
            },
        },
        {
            "status": "ok",
            "result": {
                "ok": True,
                "return_code": 0,
                "command": "pwd",
                "stdout": "/tmp\n",
                "stderr": "",
                "stdout_truncated": False,
                "stderr_truncated": False,
            },
        },
    ]

    def fake_request_json(_method: str, _url: str, _payload=None):
        return responses.pop(0)

    monkeypatch.setattr(chat_commands, "_request_json", fake_request_json)
    monkeypatch.setattr("builtins.input", lambda _prompt="": "y")

    code = chat_commands._run_command_loop(
        host="127.0.0.1",
        port=8787,
        user_id="u1",
        session_id="s1",
        command="pwd",
        timeout_seconds=5,
    )

    assert code == 0
    out = capsys.readouterr().out
    assert "shell=ok" in out
    assert "stdout:" in out


def test_run_command_loop_cancel(monkeypatch, capsys) -> None:
    response = {
        "status": "permission_required",
        "permission": {
            "tool_name": "shell_command",
            "reason": "approval needed",
            "command": "pwd",
            "risk": "low",
        },
    }

    monkeypatch.setattr(chat_commands, "_request_json", lambda _m, _u, _p=None: response)
    monkeypatch.setattr("builtins.input", lambda _prompt="": "n")

    code = chat_commands._run_command_loop(
        host="127.0.0.1",
        port=8787,
        user_id="u1",
        session_id="s1",
        command="pwd",
        timeout_seconds=None,
    )

    assert code == 1
    out = capsys.readouterr().out
    assert "Cancelled by user." in out
