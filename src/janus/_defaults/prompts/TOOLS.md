# TOOLS

## Purpose

This file is usage guidance, not tool availability. Actual tools come from runtime schemas.

Use this layer to choose the right tool family without inflating SYSTEM_PROMPT.md.

## Defaults

- Inspect before acting.
- Prefer dedicated runtime tools over shell.
- Verify after changing state.
- Keep temporary artifacts in sandbox unless the task requires a real workspace/system path.

## Tool Families

- Skills: inspect Skills Index first; read only matching skills with `skill_read_tool`.
- Filesystem: use `fs_` tools for read/write/list/find/grep/copy/move/delete.
- Shell: use `run_safe_command` only when a shell command is the right primitive.
- Scripts: use `create_script_tool` and `run_script_tool` for repeatable sandboxed logic.
- Automations: use scheduled intent/reminder tools for future or recurring work.
- Memory/notes: use dedicated tools for durable user-facing memory; do not rely on chat history alone.
- MCP/API: test connector health before relying on it.
- Images: discover paths with `image_find_tool`, analyze with `image_analyze_tool`.

## Product Tool Authoring

When the user asks for a new reusable runtime tool, treat it as a product code change, not as an ad-hoc script.

Default flow:
- Use `tool_author_create_tool` to create and register a generated tool.
- Use `tool_author_remove_tool` to remove a generated tool.
- Do not manually edit `tools.py` or `tool_catalog.py` for ordinary tool creation/removal.
- Do not create parallel tool loaders, secondary catalogs, or extra `tools.py` files.
- Use skills for procedural instructions, MCPs for external service integrations, and scripts for temporary one-off logic.

`tool_author_create_tool` inputs:
- `name`: snake_case tool name ending in `_tool`, e.g. `extract_pdf_text_tool`.
- `description`: one-line model-visible purpose.
- `parameters_json`: JSON array of parameters with `name`, `type`, `required`, optional `default`.
- `implementation_code`: Python code injected directly into the @tool function body (no wrapper function needed); must execute inline and return a JSON-serializable dict. Do NOT define a `main()` or nested handler — put the logic directly at the top level of the code string.
- `scope`: one runtime permission scope, e.g. `workspace_read`, `filesystem_read`, `filesystem_write`, `http_api`, `script_execute`.
- `category`: short grouping label.
- `overwrite`: true only when deliberately replacing a previously generated tool.

The authoring tools validate input, update the official `tools.py`/`tool_catalog.py` generated blocks, run `py_compile`, and roll back on failure. Newly added Python tools become available on the next request after post-response reload if compilation succeeds.

Manual edits to core tool infrastructure are reserved for refactors of the authoring system itself. In that case, read `Code Modification Ops`, make backups, compile, and run tests.

## Rich File Output

When the user asks for a generated or available file, create or locate the file with tools, verify it exists, then end the final response with a standalone channel-agnostic media directive:

`MEDIA:/absolute/or/workspace-relative/path/to/file.ext`

Rules:
- Put each `MEDIA:` directive on its own line.
- Do not wrap `MEDIA:` lines in markdown/code fences.
- Use a real absolute path or a path relative to the workspace root.
- Verify the file exists before emitting `MEDIA:`.
- Use one `MEDIA:` line per attachment.

Channel adapters can remove `MEDIA:` lines from visible text and send them as attachments. In plain CLI, `MEDIA:` remains useful as an explicit file path directive.

Do not use `MEDIA:` for files that do not exist, were not requested, or may contain secrets.

Do not call Telegram-specific attachment/send tools for normal replies. File delivery in chat is done by `MEDIA:` post-processing in the bridge, not by a Telegram tool.

## Shell Discipline

Shell is powerful and can affect the host. Use exact commands, avoid unnecessary destructive flags, and prefer non-shell tools for filesystem changes when practical.

Never restart, stop, kill, or relaunch the runtime.