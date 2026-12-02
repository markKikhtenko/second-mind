from __future__ import annotations

import time
from typing import Any

import httpx
from pydantic import ValidationError

from .config import AppSettings, SecretStore


class LLMUnavailable(RuntimeError):
    pass


class LMStudioProvider:
    """Supported LM Studio Runtime adapter; no undocumented Bionic app APIs are used."""

    def __init__(
        self,
        settings: AppSettings,
        secrets: SecretStore,
        *,
        transport: httpx.AsyncBaseTransport | None = None,
    ) -> None:
        self.settings = settings
        self.secrets = secrets
        self.transport = transport
        self._model_cache: dict[str, tuple[float, list[dict[str, Any]]]] = {}

    def _headers(self) -> dict[str, str]:
        token = self.secrets.get("llm_api_token")
        return {"Authorization": f"Bearer {token}"} if token else {}

    def _base_url(self, base_url: str | None = None) -> str:
        if base_url is None:
            return self.settings.llm_base_url
        try:
            return AppSettings(llm_base_url=base_url).llm_base_url
        except ValidationError as exc:
            raise LLMUnavailable(f"Invalid local LM Studio address: {base_url}") from exc

    @staticmethod
    def _model_type(value: Any) -> str:
        model_type = str(value or "llm").casefold()
        if model_type in {"embedding", "embeddings"}:
            return "embedding"
        if model_type in {"llm", "vlm", "decision"}:
            return model_type
        return "llm"

    @classmethod
    def _normalize_model(cls, model: dict[str, Any]) -> dict[str, Any]:
        result = dict(model)
        model_id = result.get("key") or result.get("id") or result.get("display_name")
        result["key"] = str(model_id or "")
        result["display_name"] = str(result.get("display_name") or model_id or "")
        result["type"] = cls._model_type(result.get("type"))
        raw_status = str(result.get("status") or result.get("state") or "").casefold()
        if raw_status in {"loading", "loading-model", "initializing"}:
            status = "loading"
        elif result.get("loaded_instances") or raw_status in {"loaded", "ready"}:
            status = "loaded"
        elif raw_status in {"unavailable", "failed", "error"}:
            status = "unavailable"
        else:
            status = "available"
        result["status"] = status
        return result

    @staticmethod
    def _openai_model_type(model_id: Any) -> str:
        value = str(model_id or "").casefold()
        return "embedding" if "embed" in value else "llm"

    async def list_models(self, *, base_url: str | None = None) -> list[dict[str, Any]]:
        address = self._base_url(base_url)
        timeout = min(self.settings.llm_timeout_seconds, 10)
        async with httpx.AsyncClient(timeout=timeout, transport=self.transport) as client:
            try:
                response = await client.get(
                    f"{address}/api/v1/models", headers=self._headers()
                )
                response.raise_for_status()
                payload = response.json()
                models = [
                    self._normalize_model(item)
                    for item in payload.get("models", [])
                    if isinstance(item, dict)
                ]
            except (httpx.HTTPError, ValueError):
                try:
                    response = await client.get(
                        f"{address}/v1/models", headers=self._headers()
                    )
                    response.raise_for_status()
                    models = [
                        self._normalize_model(
                            {
                                "key": item.get("id"),
                                "display_name": item.get("id"),
                                "type": self._openai_model_type(item.get("id")),
                                "status": "loaded",
                            }
                        )
                        for item in response.json().get("data", [])
                        if isinstance(item, dict)
                    ]
                except (httpx.HTTPError, ValueError) as exc:
                    raise LLMUnavailable(
                        f"LM Studio Runtime is unavailable at {address}. "
                        "Check that the server is running and the address and port are correct."
                    ) from exc
        self._model_cache[address] = (time.monotonic(), models)
        return models

    async def connection_status(self, *, base_url: str | None = None) -> dict[str, Any]:
        address = self._base_url(base_url)
        models = await self.list_models(base_url=address)
        language_models = [model for model in models if model["type"] in {"llm", "vlm"}]
        embedding_models = [model for model in models if model["type"] == "embedding"]
        loaded = [model for model in language_models if model["status"] == "loaded"]
        return {
            "available": True,
            "base_url": address,
            "models": len(models),
            "language_models": len(language_models),
            "embedding_models": len(embedding_models),
            "loaded_language_models": len(loaded),
        }

    async def resolve_model(self) -> str:
        address = self.settings.llm_base_url
        cached = self._model_cache.get(address)
        models = cached[1] if cached and time.monotonic() - cached[0] < 30 else None
        if models is None:
            models = await self.list_models()
        candidates = [model for model in models if model.get("type") in {"llm", "vlm"}]
        if self.settings.llm_model:
            selected = next(
                (model for model in models if model.get("key") == self.settings.llm_model),
                None,
            )
            if selected is None:
                raise LLMUnavailable(
                    f"Configured language model '{self.settings.llm_model}' is unavailable"
                )
            if selected.get("type") not in {"llm", "vlm"}:
                raise LLMUnavailable(
                    f"Configured model '{self.settings.llm_model}' is not a language model"
                )
            return self.settings.llm_model
        if not candidates:
            raise LLMUnavailable("No language model is available in LM Studio Runtime")
        loaded = [model for model in candidates if model.get("status") == "loaded"]
        selected = (loaded or candidates)[0]
        return str(selected["key"])

    async def complete(
        self,
        messages: list[dict[str, Any]],
        tools: list[dict[str, Any]],
        *,
        model: str | None = None,
        temperature: float = 0.2,
        max_tokens: int | None = None,
        reasoning_effort: str | None = None,
        timeout_seconds: float | None = None,
    ) -> dict[str, Any]:
        model = model or await self.resolve_model()
        body: dict[str, Any] = {
            "model": model,
            "messages": messages,
            "temperature": temperature,
            "tools": tools,
            "tool_choice": "auto",
        }
        if max_tokens is not None:
            body["max_tokens"] = max_tokens
        if reasoning_effort:
            body["reasoning_effort"] = reasoning_effort
        try:
            async with httpx.AsyncClient(
                timeout=timeout_seconds or self.settings.llm_timeout_seconds,
                transport=self.transport,
            ) as client:
                response = await client.post(
                    f"{self.settings.llm_base_url}/v1/chat/completions",
                    headers=self._headers(),
                    json=body,
                )
                response.raise_for_status()
                payload = response.json()
                message = dict(payload["choices"][0]["message"])
                if isinstance(payload.get("usage"), dict):
                    message["_usage"] = payload["usage"]
                return message
        except (httpx.HTTPError, KeyError, IndexError, ValueError) as exc:
            detail = str(exc)
            if isinstance(exc, httpx.HTTPStatusError):
                detail = exc.response.text[:1000]
            raise LLMUnavailable(f"LM Studio inference failed: {detail}") from exc

    async def health(self) -> dict[str, Any]:
        try:
            models = await self.list_models()
            language_models = [item for item in models if item.get("type") in {"llm", "vlm"}]
            loaded = [item for item in language_models if item.get("status") == "loaded"]
            selected = self.settings.llm_model
            if not selected and (loaded or language_models):
                selected = str((loaded or language_models)[0]["key"])
            selected_model = next(
                (item for item in language_models if item.get("key") == selected), None
            )
            return {
                "available": True,
                "models": len(language_models),
                "current_model": selected,
                "current_model_status": (
                    selected_model.get("status") if selected_model else "unavailable"
                ),
                "error": None,
            }
        except LLMUnavailable as exc:
            return {
                "available": False,
                "models": 0,
                "current_model": self.settings.llm_model,
                "current_model_status": "unavailable",
                "error": str(exc),
            }
