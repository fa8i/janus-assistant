


from agentify.core.tool import Tool  # noqa: E402

from janus.runtime.subagent_policy import wrap_subagent_with_policy  # noqa: E402


def test_subagent_policy_limits_calls_per_request() -> None:
    base = Tool(
        schema={"name": "spawn_subagent", "description": "spawn", "parameters": {"type": "object", "properties": {}}},
        func=lambda **_kwargs: {"ok": True, "status": "finished"},
    )
    wrapped = wrap_subagent_with_policy(tool=base, max_calls_per_request=1, max_instruction_chars=1000)

    first = wrapped.func(role_name="Researcher", instructions="analyze this")
    assert first["ok"] is True

    second = wrapped.func(role_name="Reviewer", instructions="review this")
    assert second["ok"] is False
    assert "budget exceeded" in second["error"]


def test_subagent_policy_rejects_large_instruction_and_bad_role() -> None:
    base = Tool(
        schema={"name": "spawn_subagent", "description": "spawn", "parameters": {"type": "object", "properties": {}}},
        func=lambda **_kwargs: {"ok": True},
    )
    wrapped = wrap_subagent_with_policy(tool=base, max_calls_per_request=2, max_instruction_chars=200)

    bad_role = wrapped.func(role_name="../bad", instructions="x")
    assert bad_role["ok"] is False

    too_big = wrapped.func(role_name="Researcher", instructions="x" * 500)
    assert too_big["ok"] is False
    assert "max_instruction_chars" in too_big["error"]
