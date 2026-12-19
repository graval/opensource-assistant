"""Provider tests: error mapping, model resolution and factory selection."""

from __future__ import annotations

import httpx
import pytest

from backend.config import Settings
from backend.llm import LLMError, LLMProviderFactory, normalize_model_name
from backend.llm.gemini import GeminiProvider
from backend.llm.ollama import OllamaProvider


def transport(handler) -> httpx.MockTransport:
    return httpx.MockTransport(handler)


def settings(**overrides) -> Settings:
    base = dict(data_dir=".", ollama_host="http://ollama.test", default_model="fake:1b")
    base.update(overrides)
    return Settings(**base)


# ----------------------------------------------------------------------- ollama
async def test_ollama_returns_completion():
    def handler(request):
        assert request.url.path == "/api/generate"
        return httpx.Response(200, json={"response": "  hello world  "})

    provider = OllamaProvider(host="http://ollama.test", model="fake:1b", transport=transport(handler))
    assert await provider.generate("prompt") == "hello world"


async def test_ollama_non_200_becomes_llm_error():
    def handler(request):
        return httpx.Response(500, text="model not found")

    provider = OllamaProvider(host="http://ollama.test", model="missing:1b", transport=transport(handler))
    with pytest.raises(LLMError) as excinfo:
        await provider.generate("prompt")
    assert "500" in str(excinfo.value)


async def test_ollama_timeout_becomes_llm_error():
    def handler(request):
        raise httpx.ReadTimeout("too slow", request=request)

    provider = OllamaProvider(host="http://ollama.test", model="fake:1b", timeout=5, transport=transport(handler))
    with pytest.raises(LLMError) as excinfo:
        await provider.generate("prompt")
    assert "timed out" in str(excinfo.value)


async def test_ollama_connection_error_becomes_llm_error():
    def handler(request):
        raise httpx.ConnectError("refused", request=request)

    provider = OllamaProvider(host="http://ollama.test", model="fake:1b", transport=transport(handler))
    with pytest.raises(LLMError):
        await provider.generate("prompt")


async def test_ollama_empty_completion_becomes_llm_error():
    def handler(request):
        return httpx.Response(200, json={"response": "   "})

    provider = OllamaProvider(host="http://ollama.test", model="fake:1b", transport=transport(handler))
    with pytest.raises(LLMError):
        await provider.generate("prompt")


async def test_ollama_malformed_json_becomes_llm_error():
    def handler(request):
        return httpx.Response(200, text="<html>proxy error</html>")

    provider = OllamaProvider(host="http://ollama.test", model="fake:1b", transport=transport(handler))
    with pytest.raises(LLMError) as excinfo:
        await provider.generate("prompt")
    assert "malformed" in str(excinfo.value)


async def test_ollama_malformed_tags_response_is_ignored():
    def handler(request):
        return httpx.Response(200, text="not json")

    provider = OllamaProvider(host="http://ollama.test", model="", transport=transport(handler))
    assert await provider.installed_models() == []


async def test_ollama_auto_detects_installed_model():
    seen = {}

    def handler(request):
        if request.url.path == "/api/tags":
            return httpx.Response(200, json={"models": [{"name": "llama3.2:1b"}, {"name": "gemma:7b"}]})
        seen["body"] = request.read()
        return httpx.Response(200, json={"response": "ok"})

    provider = OllamaProvider(
        host="http://ollama.test",
        model="",
        model_preferences=("gemma", "llama3.2:1b"),
        transport=transport(handler),
    )
    assert await provider.generate("prompt") == "ok"
    assert provider.model == "gemma:7b"


# ----------------------------------------------------------------------- gemini
async def test_gemini_requires_api_key():
    provider = GeminiProvider(api_key=None)
    with pytest.raises(LLMError):
        await provider.generate("prompt")


async def test_gemini_parses_candidates():
    def handler(request):
        assert request.headers["x-goog-api-key"] == "key-123"
        return httpx.Response(
            200,
            json={"candidates": [{"content": {"parts": [{"text": "gemini says hi"}]}}]},
        )

    provider = GeminiProvider(api_key="key-123", model="gemini-2.0-flash", transport=transport(handler))
    assert await provider.generate("prompt") == "gemini says hi"


async def test_gemini_error_status_becomes_llm_error():
    def handler(request):
        return httpx.Response(429, text="quota")

    provider = GeminiProvider(api_key="key-123", transport=transport(handler))
    with pytest.raises(LLMError):
        await provider.generate("prompt")


async def test_gemini_malformed_json_becomes_llm_error():
    def handler(request):
        return httpx.Response(200, text="not json")

    provider = GeminiProvider(api_key="key-123", transport=transport(handler))
    with pytest.raises(LLMError) as excinfo:
        await provider.generate("prompt")
    assert "malformed" in str(excinfo.value)


async def test_gemini_unexpected_parts_shape_becomes_llm_error():
    def handler(request):
        return httpx.Response(
            200, json={"candidates": [{"content": {"parts": ["not-an-object"]}}]}
        )

    provider = GeminiProvider(api_key="key-123", transport=transport(handler))
    with pytest.raises(LLMError) as excinfo:
        await provider.generate("prompt")
    assert "empty completion" in str(excinfo.value)


# ---------------------------------------------------------------------- factory
def test_factory_defaults_to_ollama():
    provider = LLMProviderFactory(settings()).create("fake:1b")
    assert isinstance(provider, OllamaProvider)
    assert provider.model == "fake:1b"


def test_factory_builds_gemini_backend():
    provider = LLMProviderFactory(settings(llm_backend="gemini", gemini_api_key="k")).create()
    assert isinstance(provider, GeminiProvider)


def test_factory_uses_gemini_default_model_for_gemini_backend():
    """OLLAMA_MODEL must not leak into a Gemini deployment."""

    config = settings(
        llm_backend="gemini",
        gemini_api_key="k",
        default_model="gemma4:12b",
        gemini_model="gemini-2.0-flash",
    )
    factory = LLMProviderFactory(config)

    assert factory.default_model() == "gemini-2.0-flash"
    assert factory.create().model == "gemini-2.0-flash"


def test_factory_uses_ollama_default_model_for_ollama_backend():
    config = settings(default_model="llama3.2:3b")
    factory = LLMProviderFactory(config)

    assert factory.default_model() == "llama3.2:3b"
    assert factory.create().model == "llama3.2:3b"


def test_factory_rejects_unknown_backend():
    with pytest.raises(ValueError):
        LLMProviderFactory(settings(llm_backend="carrier-pigeon")).create()


def test_factory_uses_configured_default_model():
    provider = LLMProviderFactory(settings(default_model="llama3.2:1b")).create()
    assert provider.model == "llama3.2:1b"


def test_factory_keeps_blank_ollama_model_for_auto_detection():
    """An unset OLLAMA_MODEL must stay empty so the provider probes /api/tags."""

    provider = LLMProviderFactory(settings(default_model="")).create()
    assert isinstance(provider, OllamaProvider)
    assert provider.model == ""


@pytest.mark.parametrize(
    "raw,expected",
    [
        ("llma3.2:1b", "llama3.2:1b"),
        (" llama3.2:3b ", "llama3.2:3b"),
        ("gemma4:12b", "gemma4:12b"),
        ("", ""),
    ],
)
def test_normalize_model_name(raw, expected):
    assert normalize_model_name(raw) == expected
