from __future__ import annotations

import json

import httpx
import pytest

from second_mind.config import AppSettings, MemorySecretStore
from second_mind.llm import LLMUnavailable, LMStudioProvider


def runtime_transport() -> httpx.MockTransport:
    def handler(request: httpx.Request) -> httpx.Response:
        assert request.url.host == "127.0.0.1"
        assert request.url.port == 1235
        if request.url.path == "/api/v1/models":
            return httpx.Response(
                200,
                json={
                    "models": [
                        {
                            "key": "openai/gpt-oss-20b",
                            "display_name": "GPT OSS 20B",
                            "type": "llm",
                            "loaded_instances": [{"id": "openai/gpt-oss-20b"}],
                        },
                        {
                            "key": "nomic/embed-text",
                            "display_name": "Nomic Embed",
                            "type": "embedding",
                            "loaded_instances": [],
                        },
                        {
                            "key": "other/model",
                            "display_name": "Other Model",
                            "type": "llm",
                            "status": "loading",
                        },
                    ]
                },
            )
        return httpx.Response(404)

    return httpx.MockTransport(handler)


@pytest.mark.asyncio
async def test_models_use_unsaved_address_and_expose_type_and_status() -> None:
    provider = LMStudioProvider(
        AppSettings(), MemorySecretStore(), transport=runtime_transport()
    )

    models = await provider.list_models(base_url="http://127.0.0.1:1235/")

    assert provider.settings.llm_base_url == "http://127.0.0.1:1234"
    assert [(item["key"], item["type"], item["status"]) for item in models] == [
        ("openai/gpt-oss-20b", "llm", "loaded"),
        ("nomic/embed-text", "embedding", "available"),
        ("other/model", "llm", "loading"),
    ]


@pytest.mark.asyncio
async def test_connection_status_separates_language_and_embedding_models() -> None:
    provider = LMStudioProvider(
        AppSettings(), MemorySecretStore(), transport=runtime_transport()
    )

    status = await provider.connection_status(base_url="http://127.0.0.1:1235")

    assert status == {
        "available": True,
        "base_url": "http://127.0.0.1:1235",
        "models": 3,
        "language_models": 2,
        "embedding_models": 1,
        "loaded_language_models": 1,
    }


@pytest.mark.asyncio
async def test_embedding_model_cannot_be_resolved_as_main_llm() -> None:
    settings = AppSettings(
        llm_base_url="http://127.0.0.1:1235", llm_model="nomic/embed-text"
    )
    provider = LMStudioProvider(
        settings, MemorySecretStore(), transport=runtime_transport()
    )

    with pytest.raises(LLMUnavailable, match="not a language model"):
        await provider.resolve_model()


@pytest.mark.asyncio
async def test_model_resolution_uses_real_key_not_display_name() -> None:
    settings = AppSettings(llm_base_url="http://127.0.0.1:1235")
    provider = LMStudioProvider(
        settings, MemorySecretStore(), transport=runtime_transport()
    )

    assert await provider.resolve_model() == "openai/gpt-oss-20b"


@pytest.mark.asyncio
async def test_external_address_is_rejected_before_connection() -> None:
    provider = LMStudioProvider(AppSettings(), MemorySecretStore())

    with pytest.raises(LLMUnavailable, match="Invalid local LM Studio address"):
        await provider.list_models(base_url="https://example.com/v1")


@pytest.mark.asyncio
async def test_cold_model_load_is_separate_from_inference_timing() -> None:
    requests: list[tuple[str, str, dict[str, object]]] = []

    def handler(request: httpx.Request) -> httpx.Response:
        body = json.loads(request.content or b"{}")
        requests.append((request.method, request.url.path, body))
        if request.url.path == "/api/v1/models":
            return httpx.Response(
                200,
                json={
                    "models": [
                        {
                            "key": "openai/gpt-oss-20b",
                            "display_name": "GPT OSS 20B",
                            "type": "llm",
                            "loaded_instances": [],
                        }
                    ]
                },
            )
        if request.url.path == "/api/v1/models/load":
            return httpx.Response(
                200,
                json={
                    "type": "llm",
                    "instance_id": "gpt-oss-instance",
                    "load_time_seconds": 1.25,
                    "status": "loaded",
                },
            )
        if request.url.path == "/v1/chat/completions":
            return httpx.Response(
                200,
                json={
                    "choices": [{"message": {"content": "ok", "tool_calls": []}}],
                    "usage": {"prompt_tokens": 10, "completion_tokens": 1},
                },
            )
        return httpx.Response(404)

    provider = LMStudioProvider(
        AppSettings(
            llm_base_url="http://127.0.0.1:1235",
            llm_model="openai/gpt-oss-20b",
        ),
        MemorySecretStore(),
        transport=httpx.MockTransport(handler),
    )

    result = await provider.complete(
        [{"role": "user", "content": "test"}],
        [],
        reasoning_effort="low",
    )

    assert [path for _method, path, _body in requests] == [
        "/api/v1/models",
        "/api/v1/models/load",
        "/v1/chat/completions",
    ]
    assert requests[-1][2]["reasoning_effort"] == "low"
    assert result["_timing"]["runtime_load_ms"] == 1250
    assert result["_timing"]["model_was_loaded"] is False
    assert result["_timing"]["inference_ms"] >= 0
