# JANUS — Development Guide

Technical companion to the user-facing [README](../README.md).

## Package layout

```
src/janus/
├── paths.py          # central path resolution (checkout vs XDG mode, env overrides)
├── i18n.py           # bilingual EN/ES helper: t(en, es) — strings live at call sites
├── _defaults/        # package data seeded into fresh XDG homes (genericized
│                     #   prompts, skills, hardened permission_policy.json, env.example)
├── runtime/          # FastAPI runtime (former services/agent-runtime/app)
│   ├── main.py       # app entry — uvicorn janus.runtime.main:app
│   ├── runtime.py    # AgentRuntime facade (memory, prompts, sessions, streaming)
│   ├── mcp_registry.py   # connector store + stdio/sse invocation (portable command
│   │                     #   resolution, env_hints from environment)
│   ├── mcp_catalog.py    # declarative catalog of known MCPs + lifecycle states
│   └── ...           # tools, permissions, automations, risk classifiers
├── cli/              # CLI (former services/agent-runtime/cli)
│   ├── main.py       # argparse entry → console scripts `janus` and `assistant`
│   └── commands/     # chat/repl, status, onboard, mcp, telegram, serve, system...
└── telegram/bot.py   # Telegram bridge (HTTP client of the runtime; optional extra)

tests/                # pytest suite (runtime + telegram); conftest adds src/ fallback
services/agent-runtime/{config,data,sandbox,scripts,systemd}   # runtime assets & ops
docs/personal_assistant_mvp/   # prompt layers used in checkout mode
SKILLS/                        # skills used in checkout mode
```

`pip install -e ".[dev,telegram]"` gives you the `janus` entry point and the
test dependencies. Extras: `telegram`, `voice`, `memory-redis`,
`memory-elasticsearch`, `all`.

## Path resolution & profiles (janus.paths)

Single source of truth for every location. `JANUS_HOME` resolution:
`JANUS_HOME` env (legacy `AGENT_REPO_ROOT`) > `JANUS_PROFILE` env > active
profile from `~/.config/janus/profiles.json` > detected checkout (walking up
from cwd and from the installed package) > XDG `~/.local/share/janus`.
Derived paths still honor their specific env vars (`AGENT_SANDBOX_DIR`,
`AGENT_SETTINGS_PATH`, prompt-layer vars, ...).

Profiles (`create_profile` / `set_active_profile` / `remove_profile`) are
isolated homes seeded from `janus/_defaults`; removing one never deletes its
directory. `detect_existing_config(home)` reports counters only (env keys
set, enabled connectors, databases) — never secret values — and powers the
onboarding "use existing vs create pristine profile" question.
`is_headless()` (override `JANUS_HEADLESS`) drives browser-vs-copyable-link
auth flows. `.env` is loaded **only** from `JANUS_HOME` — never from an
arbitrary cwd — and is chmod 600 whenever the CLI writes it.

## Hermetic tests

`tests/conftest.py` creates a temp `JANUS_HOME` (seeded), forces stub mode
and strips real credentials from the environment at import time. No test can
read or mutate a personal checkout config or call external services with
real tokens. Anything that needs a "configured" home builds a fake one in
`tmp_path` (see `tests/runtime/test_profiles_isolation.py`). For manual E2E
runs of `janus onboard`, also isolate `XDG_CONFIG_HOME` if you don't want
the run to touch your real `~/.config/janus/config.json`.

Note: `tool_author_create_tool` rewrites `runtime/tools.py` in place, so
self-authored tools require an editable/checkout install (site-packages
edits would be lost on reinstall).

## MCP lifecycle

`mcp_catalog.CATALOG` declares the known connectors (npm package, command,
required env vars, human descriptions). `connector_state()` merges catalog +
registry + filesystem + environment into one of: `ready / disabled /
needs_credentials / needs_install / needs_config / available / unknown`.
Connector configs store bare command names; `MCPRegistry.resolve_stdio_command`
resolves them against `<data>/integrations/mcp/<id>/node_modules/.bin` and
PATH, and re-roots stale absolute paths from other machines. Secrets are
resolved from the environment via `env_hints` (empty inline values never
shadow real env vars).

## i18n

`t(english, spanish, **fmt)` — both strings inline at the call site.
Language: `JANUS_LANG` env > CLI config `lang` (set by onboarding or
`janus config set --lang`) > system locale > English. Keep technical
identifiers and log lines in English; translate UX surfaces only.

## LLM providers

Provider defaults live in `janus.runtime.model_defaults`. Cloud providers use a
closed model allow-list and require their matching API key. `codex` uses OAuth
through the Codex CLI. `local` is intentionally different: it accepts any
non-empty model name and uses `LOCAL_API_BASE` to connect to a server exposing
the Chat Completions API SDK interface. Agentify receives that URL through
`AgentConfig.client_config_override`.

## VPS / systemd deployment

`services/agent-runtime/scripts/run_runtime.sh` is still the unit
entrypoint (`janus-runtime` user unit template, legacy `agentify-runtime`
system unit). It now does `pip install -e ".[telegram]"` (unless
`AGENT_RUNTIME_SKIP_PIP_INSTALL=true`), starts `python -m janus.telegram`
when a token is configured, and execs `uvicorn janus.runtime.main:app`.
**Deploy note:** after pulling this restructure on a host that skips pip
install, run `pip install -e ".[telegram]"` once manually.

## Tests & CI

```bash
pytest -q                      # whole suite (runtime + telegram)
python -m compileall src/janus # syntax check
```

CI (`.github/workflows/runtime-ci.yml`): Python 3.12, editable install,
compileall, CLI smoke (`janus --help`), pytest.

## Packaging roadmap (Linux/macOS executables)

Current state already supports `pip install` / `pipx install` from the repo
and a wheel via `services/agent-runtime/scripts/package_runtime.sh`
(`python -m build`). The XDG mode + `_defaults` seeding was designed so a
frozen binary (PyInstaller/briefcase) only needs to bundle the package and
call `janus.cli.main:entrypoint`. Open items: PyPI name check, signing,
per-OS launchers, and bundling Node.js guidance for npm MCPs.
