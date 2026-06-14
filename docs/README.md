# Janus Documentation

Application documentation, prompts, and assistant skills live under `personal_assistant_mvp/`.

The old `agentify` library documentation was moved to `_legacy_agentify_repo/docs/` during repository cleanup.

## Local LLMs

Janus supports local LLMs through Agentify's `local` provider. Configure it with
`janus onboard` or by setting these values in the active profile `.env`:

```bash
AGENT_PROVIDER=local
AGENT_MODEL=your-local-model
LOCAL_API_BASE=http://localhost:1234/v1
# LOCAL_API_KEY=optional-if-your-server-requires-it
```

The local server must expose the Chat Completions API SDK interface, including a
`/v1/chat/completions` endpoint. Model names are free-form for the `local`
provider and can be switched live with `/model local <name>`. Load the model
with enough context for Janus' system prompt, tools and the user request. If the
server returns `n_keep >= n_ctx`, increase its context length or reduce enabled
tools/prompts.
