# Agent Runtime Service (ops assets)

> **Note (2026-06):** the runtime/CLI/bot source code moved to the installable
> package `src/janus/` (see `docs/DEVELOPMENT.md`). This directory keeps the
> operational assets: `scripts/` (run/install/package), the `systemd/`
> template, `config/permission_policy.json`, and the git-ignored personal
> `data/` and `sandbox/`. Command examples below that mention
> `assistant_cli.py` correspond to the `janus` CLI now.

Local runtime service for the JANUS assistant.

If provider credentials are missing, the runtime automatically falls back to
stub mode to keep local integration unblocked.

## Run Locally

```bash
pip install -e ".[telegram]"
janus serve
```

Or use the helper script (same entrypoint systemd uses):

```bash
services/agent-runtime/scripts/run_runtime.sh
```

## systemd Services

The runtime can be installed as a systemd service. On the Janus host, prefer the
system-level service when operating the long-running assistant:

```bash
sudo systemctl start agentify-runtime
sudo systemctl status agentify-runtime
```

`agentify-runtime` is managed by system-level systemd (`sudo systemctl`) on the
legacy VPS deployment. For portable installs, prefer the user-level unit: run
`scripts/install_user_service.sh`, which renders the template in
`services/agent-runtime/systemd/janus-runtime.service` with the actual checkout
path and installs it as `systemctl --user` service `janus-runtime`.

Only one runtime service should be active at a time because the runtime binds
`127.0.0.1:8787` and starts the Telegram bot. If both services run together,
one process can fail to bind the API port and Telegram can reject duplicate
`getUpdates` polling. The unused unit does not need to be removed as long as it
is stopped and disabled.

## CLI (usable now)

Use the built-in CLI wrapper to interact with runtime from terminal:

```bash
python services/agent-runtime/cli/assistant_cli.py chat "hello"
python services/agent-runtime/cli/assistant_cli.py run "pwd"
python services/agent-runtime/cli/assistant_cli.py run "cp -r src dst" --timeout 30
python services/agent-runtime/cli/assistant_cli.py repl
python services/agent-runtime/cli/assistant_cli.py doctor
python services/agent-runtime/cli/assistant_cli.py setup
python services/agent-runtime/cli/assistant_cli.py onboard
python services/agent-runtime/cli/assistant_cli.py chat "run command pwd" --scope shell_command
python services/agent-runtime/cli/assistant_cli.py permissions list --user-id cli_user
python services/agent-runtime/cli/assistant_cli.py permissions policy
python services/agent-runtime/cli/assistant_cli.py reminders list --user-id cli_user
python services/agent-runtime/cli/assistant_cli.py mcp list
python services/agent-runtime/cli/assistant_cli.py mcp add --connector-id weather-sse --kind sse --description "Weather MCP" --config-json '{"url":"https://example.com/sse"}'
python services/agent-runtime/cli/assistant_cli.py mcp remove weather-sse
python services/agent-runtime/cli/assistant_cli.py memory conversations --user-id cli_user
python services/agent-runtime/cli/assistant_cli.py memory history --user-id cli_user --session-id cli_session
python services/agent-runtime/cli/assistant_cli.py memory delete --user-id cli_user --session-id cli_session
python services/agent-runtime/cli/assistant_cli.py audit list --user-id cli_user
python services/agent-runtime/cli/assistant_cli.py config show
python services/agent-runtime/cli/assistant_cli.py config set --host 127.0.0.1 --port 8787 --user-id me
python services/agent-runtime/cli/assistant_cli.py config set --stream
python services/agent-runtime/cli/assistant_cli.py config set --no-stream
python services/agent-runtime/cli/assistant_cli.py config reset
```

Install global command (`assistant`):

```bash
services/agent-runtime/scripts/install_cli.sh
assistant doctor
assistant repl
```

In REPL, use `/help` to list interactive commands (`/stream`, `/scope`, `/session`, `/new`, `/grants`, `/user`, `/auto`, etc.).

Streaming is enabled by default in the CLI config. You can override per call with
`--stream` or `--no-stream`.

## Endpoints

- `GET /health`
- `POST /chat`
- `GET /permissions?user_id=...`
- `GET /permissions/policy`
- `POST /permissions/decision`
- `POST /tools/run-safe-command`
- `POST /reminders`
- `GET /reminders?user_id=...`
- `POST /reminders/{id}/cancel`
- `GET /mcp/connectors`
- `POST /mcp/connectors/{id}/enable`
- `POST /mcp/connectors/{id}/disable`
- `POST /mcp/connectors`
- `DELETE /mcp/connectors/{id}`
- `GET /audit/events`
- `GET /memory/conversations`
- `GET /memory/history?user_id=...&session_id=...`
- `DELETE /memory/history?user_id=...&session_id=...`

## Runtime Mode

- `AGENT_RUNTIME_MODE=agentify` (default): use the `agentify-core` runtime.
- `AGENT_RUNTIME_MODE=stub`: always return stub replies.

Useful env vars:

- `AGENT_PROVIDER` (default: `deepseek`)
- `AGENT_MODEL` (default: `deepseek-v4-flash`)

Provider/model defaults are centralized in `services/agent-runtime/app/model_defaults.py`.
Change that file to update the default runtime model and the `/pro` and `/flash`
presets without editing each script separately.
- `AGENT_NAME` (default: `DesktopAssistant`)
- `AGENT_SYSTEM_PROMPT`
- `AGENT_SYSTEM_PROMPT_PATH` (default: `docs/personal_assistant_mvp/SYSTEM_PROMPT.md`)
- `AGENT_IDENTITY_PATH` (default: `docs/personal_assistant_mvp/IDENTITY.md`)
- `AGENT_SOUL_PATH` (default: `docs/personal_assistant_mvp/SOUL.md`)
- `AGENT_USER_PROMPT_PATH` (default: `docs/personal_assistant_mvp/USER.md`)
- `AGENT_SKILLS_DIR` (default: `SKILLS`)
- `AGENT_SKILLS_PROMPT_ENABLED` (default: `true`)
- `AGENT_SKILLS_PROMPT_MODE` (`index` default, `full` to inject full skill files)
- `AGENT_SUBAGENT_ENABLED` (default: `true`)
- `AGENT_SUBAGENT_MAX_CALLS_PER_REQUEST` (default: `2`)
- `AGENT_SUBAGENT_MAX_INSTRUCTION_CHARS` (default: `3000`)
- `AGENT_TIMEOUT` (default: `300`)
- `AGENT_TOOL_TIMEOUT` (default: `300`)
- `AGENT_SANDBOX_DIR` (default: `services/agent-runtime/sandbox`)
- `AGENT_WORKSPACE_DIR` (default: repository root)
- `AGENT_NOTIFICATIONS_ENABLED` (default: `true`)
- `AGENT_NOTIFICATION_APP_NAME` (default: `Janus`)
- `AGENT_PERMISSION_POLICY_PATH` (default: `services/agent-runtime/config/permission_policy.json`)
- `AGENT_CLI_STREAM_DEFAULT` (default: `true`)
- `AGENT_HTTP_ALLOWED_HOSTS` (optional comma-separated host/domain allowlist)
- `AGENT_HTTP_ALLOW_PRIVATE` (default: `false`; blocks localhost/private hosts)
- `AGENT_SETTINGS_PATH` (default: `services/agent-runtime/data/agent_settings.json`)
- `AGENT_MEMORY_STORE` (`in_memory` default, or `sqlite`, `redis`, `elasticsearch`)
- `AGENT_MEMORY_SQLITE_PATH` (default: `services/agent-runtime/data/memory.db`)
- `AGENT_MEMORY_REDIS_URL` / `AGENT_MEMORY_REDIS_PREFIX` (when using `redis`)
- `AGENT_MEMORY_ELASTIC_URL` / `AGENT_MEMORY_ELASTIC_API_KEY` / `AGENT_MEMORY_ELASTIC_INDEX`

Permission defaults are loaded from `services/agent-runtime/config/permission_policy.json`.
User-level decisions stored in SQLite always override file defaults.

System prompt precedence is:
1) `AGENT_SYSTEM_PROMPT` env override,
2) layered prompt files in order: `SYSTEM_PROMPT.md`, `IDENTITY.md`, `SOUL.md`, `USER.md`,
3) dynamic runtime indexes for skills and MCP connectors,
4) built-in fallback prompt if the system prompt file is unavailable.

Layer responsibilities are: `SYSTEM_PROMPT.md` for operational rules,
`IDENTITY.md` for what the agent is, `SOUL.md` for personality/interaction
style, and `USER.md` for stable user preferences.

Conversation memory store options come from `agentify-core` memory backends. Use
`in_memory` for ephemeral sessions, `sqlite` for local persistence, and
`redis`/`elasticsearch` for shared multi-process deployments.

## Built-in MVP Tools

- `system_info_tool`
- `notes_create_tool`
- `notes_list_tool`
- `reminder_create_tool`
- `reminder_list_tool`
- `reminder_cancel_tool`
- `task_plan_create_tool`
- `task_plan_list_tool`
- `task_plan_update_step_tool`
- `task_plan_close_tool`
- `workspace_overview_tool`
- `skill_list_tool`
- `skill_read_tool`
- `skill_write_tool`
- `skill_remove_tool`
- `mcp_proxy_tool`
- `mcp_connectors_list_tool`
- `mcp_connector_upsert_tool`
- `mcp_connector_remove_tool`
- `agent_config_get_tool`
- `agent_config_set_tool`
- `spawn_subagent` (session-scoped delegation tool)
- `http_request_tool`
- `create_script_tool` (sandboxed)
- `run_script_tool` (sandboxed)
- `find_files_tool` (sandboxed)
- `copy_directory_tool` (sandboxed)
- `move_path_tool` (sandboxed)
- `sync_directory_tool` (sandboxed)
- `list_files` (sandboxed)
- `read_file` (sandboxed)
- `write_file` (sandboxed)
- `run_safe_command` (guardrailed shell execution)

`run_safe_command` executes shell commands via argv parsing (no `shell=True`) with
timeout/output guardrails, and requires explicit user approval before execution.

`http_request_tool` enables controlled internet/API access with permission checks,
risk classification, host policy controls, and response truncation.

Filesystem write operations (`copy_directory_tool`, `move_path_tool`,
`sync_directory_tool`, `write_file`) also include permission risk context in
challenges (`risk` + operation summary) before execution.

Script execution via `run_script_tool` is protected by `script_execute`
permission scope and runs with timeout/output limits.

Runtime self-configuration via `agent_config_set_tool` is protected by
`agent_config` scope. High-risk keys require
`confirmation_phrase="I_UNDERSTAND"` in tool input.

Planning tools let the agent maintain a persistent multi-step execution plan
per user and update step state while working. `workspace_overview_tool`
provides project-aware context from `AGENT_WORKSPACE_DIR`.

For token control, skills are injected as an index by default (`AGENT_SKILLS_PROMPT_MODE=index`).
The agent can then read specific skill files on demand with `skill_read_tool`.

Skills can also be self-managed by the agent with `skill_write_tool` and
`skill_remove_tool` (protected by `agent_config` scope).

Project skill examples include media ingestion and web search bootstrap under
`SKILLS/`.

Subagent delegation is available through `spawn_subagent` and protected by the
`subagent_spawn` permission scope, with per-request delegation budget controls.

Dynamic MCP connector invocation supports stdio JSON-RPC connectors and basic
HTTP/SSE-style JSON-RPC POST connectors. Use `mcp_proxy_tool` with
`action="tools/list"` or `action="tools/call"` and JSON payload.

The runtime starts an internal reminder scheduler that marks due reminders as
`triggered`, emits log events, and attempts Linux desktop notifications via
`notify-send`.

## Example Request

```bash
curl -X POST http://127.0.0.1:8787/chat \
  -H "Content-Type: application/json" \
  -d '{
    "message": "hola",
    "session_id": "sess-1",
    "user_id": "user-1",
    "stream": false
  }'
```

### Permission Flow (MVP)

Permissions are enforced at tool execution time. The agent decides when to call
tools; if a protected scope is needed and not granted, `/chat` returns:

- `status: "permission_required"`
- `permission.tool_name`

To continue, the UI can:

1. call `POST /permissions/decision` with `allow_once`, or
2. persist policy with `allow_always` / `deny_always`.

Special rule for `shell_command`: runtime requires explicit approval per command.
If a client sends `allow_always` for `shell_command`, runtime stores effective
policy as `ask_every_time`.

For direct deterministic shell execution (without planner ambiguity), use
`assistant run "<command>"` which calls `/tools/run-safe-command`.

`assistant run` accepts `--timeout` (1-60s). Shell execution always requests
explicit approval before running the command.

Audit events for shell execution include command context and execution metrics:
`command`, `risk`, `return_code`, `duration_ms`, and truncation flags.

Filesystem operation events are also recorded with risk and metrics:
`filesystem_operation_permission_required`, `filesystem_operation_blocked`,
`filesystem_operation_run`.

For one-off approval in the next chat call, include:

```json
{
  "metadata": {
    "permission_grants": ["notes_write"],
    "requested_scopes": ["notes_write"]
  }
}
```

`requested_scopes` is optional metadata for clients, but permission enforcement
does not depend on keyword preflight.

## Packaging Baseline (F3)

Create a distributable tarball:

```bash
services/agent-runtime/scripts/package_runtime.sh
```

This generates `services/agent-runtime/dist/agent-runtime-mvp-<version>.tar.gz`.

## Tests

Run runtime tests locally:

```bash
pip install -r services/agent-runtime/requirements.txt
pip install openai pytest
pytest services/agent-runtime/tests -q
```

GitHub Actions workflow `.github/workflows/runtime-ci.yml` runs this suite on
Python 3.11 and 3.12 for runtime-related changes.

## Optional systemd --user service

Install unit file:

```bash
services/agent-runtime/scripts/install_user_service.sh
```

Then enable and run:

```bash
systemctl --user enable --now janus-runtime.service
systemctl --user status janus-runtime.service
```
