DEFAULT_AGENT_PROVIDER = "deepseek"
DEFAULT_AGENT_MODEL = "deepseek-v4-flash"

# Providers selectable during onboarding. `key_env` is the environment variable
# that must hold the API key, `models` are the choices offered by the wizard
# and accepted by the runtime /model endpoint.
PROVIDERS = {
    "deepseek": {
        "label": "DeepSeek",
        "key_env": "DEEPSEEK_API_KEY",
        "default_model": "deepseek-v4-flash",
        "models": ["deepseek-v4-flash", "deepseek-v4-pro"],
    },
    "openai": {
        "label": "OpenAI",
        "key_env": "OPENAI_API_KEY",
        "default_model": "gpt-5.4-mini",
        "models": ["gpt-5.4-mini", "gpt-5.4", "gpt-5.5"],
    },
    "gemini": {
        "label": "Google Gemini",
        "key_env": "GEMINI_API_KEY",
        "default_model": "gemini-2.5-flash",
        "models": ["gemini-2.5-flash", "gemini-2.5-pro"],
    },
    "anthropic": {
        "label": "Anthropic Claude",
        "key_env": "ANTHROPIC_API_KEY",
        "default_model": "claude-sonnet-4-6",
        "models": ["claude-sonnet-4-6", "claude-opus-4-8", "claude-haiku-4-5-20251001"],
    },
    # Codex authenticates through the ChatGPT subscription via `codex login`
    # (OAuth device flow), not an API key. `key_env` is a sentinel so the rest
    # of the code can treat providers uniformly; the runtime and doctor skip the
    # API-key check for codex. `oauth` marks the OAuth login path.
    "codex": {
        "label": "Codex (ChatGPT OAuth)",
        "key_env": "CODEX_AUTH",
        "default_model": "gpt-5.4",
        "models": ["gpt-5.4", "gpt-5.4-mini", "gpt-5.5"],
        "oauth": True,
    },
    "local": {
        "label": "Local Chat Completions-compatible",
        "key_env": None,
        "default_model": "local-model",
        "models": ["local-model", "llama3.1", "qwen2.5", "mistral"],
        "local": True,
    },
}


# Dedicated image-analysis (vision) models, independent of the chat model. The
# agent can analyze images with any of these without changing the chat provider.
DEFAULT_VISION_PROVIDER = "gemini"
VISION_PROVIDERS = {
    "gemini": {
        "label": "Google Gemini",
        "key_env": "GEMINI_API_KEY",
        "default_model": "gemini-2.5-flash",
        "models": ["gemini-2.5-flash", "gemini-2.5-pro"],
    },
    "openai": {
        "label": "OpenAI GPT",
        "key_env": "OPENAI_API_KEY",
        "default_model": "gpt-5.4-mini",
        "models": ["gpt-5.4-mini", "gpt-5.4"],
    },
    "anthropic": {
        "label": "Anthropic Claude",
        "key_env": "ANTHROPIC_API_KEY",
        "default_model": "claude-sonnet-4-6",
        "models": ["claude-sonnet-4-6", "claude-opus-4-8"],
    },
}

# Speech-to-text backends for Telegram voice notes. `local=True` means the model
# runs on this machine (CPU/RAM cost) instead of a cloud API.
DEFAULT_VOICE_BACKEND = "gemini"
VOICE_BACKENDS = {
    "gemini": {
        "label": "Google Gemini (cloud)",
        "key_env": "GEMINI_API_KEY",
        "default_model": "gemini-2.5-flash",
        "local": False,
        "models": ["gemini-2.5-flash", "gemini-2.5-pro"],
    },
    "whisper": {
        "label": "OpenAI Whisper (local)",
        "key_env": None,
        "default_model": "base",
        "local": True,
        "models": ["tiny", "base", "small", "medium", "large"],
        "pip_extra": "voice",
        "warning_en": "Runs locally on CPU/RAM (model weights are downloaded on "
                      "first use). Not recommended on low-RAM VPS; prefer Gemini there.",
        "warning_es": "Se ejecuta localmente con CPU/RAM (los pesos se descargan en "
                      "el primer uso). No recomendado en VPS con poca RAM; allí usa Gemini.",
    },
}


def is_known_vision_provider(name: str) -> bool:
    return name.strip().lower() in VISION_PROVIDERS


def is_known_voice_backend(name: str) -> bool:
    return name.strip().lower() in VOICE_BACKENDS


def voice_backend_is_local(name: str) -> bool:
    spec = VOICE_BACKENDS.get(name.strip().lower())
    return bool(spec and spec.get("local"))


def provider_uses_oauth(provider: str) -> bool:
    """True for providers that authenticate via an OAuth login, not an API key."""
    spec = PROVIDERS.get(provider.strip().lower())
    return bool(spec and spec.get("oauth"))


def provider_is_local(provider: str) -> bool:
    spec = PROVIDERS.get(provider.strip().lower())
    return bool(spec and spec.get("local"))


def is_known_provider(name: str) -> bool:
    return name.strip().lower() in PROVIDERS


def is_allowed_model(provider: str, model_name: str) -> bool:
    provider_name = provider.strip().lower()
    model = model_name.strip()
    if not model:
        return False
    if provider_is_local(provider_name):
        return True
    return model in ALLOWED_MODEL_NAMES

MODEL_PRESETS = {
    "pro": {
        "label": "Pro",
        "provider": DEFAULT_AGENT_PROVIDER,
        "model": "deepseek-v4-pro",
    },
    "flash": {
        "label": "Flash",
        "provider": DEFAULT_AGENT_PROVIDER,
        "model": "deepseek-v4-flash",
    },
}

ALLOWED_MODEL_NAMES = frozenset(
    {DEFAULT_AGENT_MODEL}
    | {model for spec in PROVIDERS.values() for model in spec["models"]}
)


def get_model_preset(name: str) -> dict[str, str]:
    return dict(MODEL_PRESETS[name])


def format_model_preset(name: str) -> str:
    preset = MODEL_PRESETS[name]
    return f"{preset['provider']}/{preset['model']}"


def provider_key_env(provider: str) -> str:
    spec = PROVIDERS.get(provider.strip().lower())
    if spec:
        return spec.get("key_env") or ""
    return "OPENAI_API_KEY"
