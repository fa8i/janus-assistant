"""Selectable image (vision) and voice (speech-to-text) models."""

from janus.runtime.model_defaults import (
    DEFAULT_VISION_PROVIDER,
    DEFAULT_VOICE_BACKEND,
    VISION_PROVIDERS,
    VOICE_BACKENDS,
    is_known_vision_provider,
    is_known_voice_backend,
    voice_backend_is_local,
)


def test_vision_providers_registry() -> None:
    assert DEFAULT_VISION_PROVIDER in VISION_PROVIDERS
    # the user asked specifically for Gemini and GPT (openai) image options
    assert {"gemini", "openai"} <= set(VISION_PROVIDERS)
    for spec in VISION_PROVIDERS.values():
        assert spec["default_model"] in spec["models"]
        assert spec["key_env"]
    assert is_known_vision_provider("Gemini") is True
    assert is_known_vision_provider("nope") is False


def test_voice_backends_registry() -> None:
    assert DEFAULT_VOICE_BACKEND in VOICE_BACKENDS
    assert {"gemini", "whisper"} <= set(VOICE_BACKENDS)
    # gemini is cloud, whisper is local with a RAM warning
    assert voice_backend_is_local("gemini") is False
    assert voice_backend_is_local("whisper") is True
    whisper = VOICE_BACKENDS["whisper"]
    assert whisper["local"] is True
    assert whisper["warning_en"] and whisper["warning_es"]
    assert whisper.get("pip_extra") == "voice"
    assert is_known_voice_backend("whisper") is True
    assert is_known_voice_backend("nope") is False
