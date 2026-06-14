# Changelog

All notable changes to this project are documented here. The format is based on
[Keep a Changelog](https://keepachangelog.com/en/1.1.0/), and the project aims to
follow [Semantic Versioning](https://semver.org/spec/v2.0.0.html).

## [Unreleased]

## [0.2.1] - 2026-06-14

### Added
- Selectable image-analysis model (`AGENT_VISION_PROVIDER` / `AGENT_VISION_MODEL`:
  Gemini, OpenAI/GPT or Anthropic), independent of the chat model.
- Selectable voice-transcription backend (`AGENT_VOICE_BACKEND`): Gemini cloud or
  local Whisper, with a low-RAM warning for Whisper; wired into onboarding.
- Language-aware prompt layers: the agent personality (SOUL) seeds in English by
  default and switches to Spanish when Spanish is chosen during onboarding.
- `mcp_connector_set_credentials_tool`: the agent can save MCP credentials the
  user provides in chat (validated against the catalog, written to `.env`,
  never echoed).
- Installers: `install.sh` (curl) and an npm launcher (`npm install -g`), plus
  the existing pipx path.
- Local LLM provider support via Agentify `local`: onboarding now accepts a
  Chat Completions API SDK base URL and a free-form local model name.

### Changed
- Plain-text, executive output by default — no markdown bold, tables or headers
  in replies (they render badly in CLI/Telegram).
- Relicensed from MIT to the Business Source License 1.1.

### Fixed
- Codex `codex_thread` memory: the system prompt is reapplied every turn so it
  survives context compaction (requires `agentify-core >= 0.6.3`).
- Removed an undefined-name bug in `janus mcp` artifact listing.

## [0.2.0]

- Packaged runtime, CLI and Telegram bridge with profiles, resumable onboarding,
  the MCP connector catalog with guided auth, and the Codex (ChatGPT OAuth)
  provider.
