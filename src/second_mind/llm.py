from __future__ import annotations

import asyncio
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
        self._load_lock = asyncio.Lock()
        self.last_warmup: dict[str, Any] | None = None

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
        async with httpx.AsyncClient(timeout=timeout, transport=self.transport,trust_env=False) as client:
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
                                "capabilities":item.get("capabilities"),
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

    async def load_model(self, model: str | None = None) -> dict[str, Any]:
        """Explicitly load a model and expose Runtime-reported cold-load timing."""
        async with self._load_lock:
            return await self._load_model(model)

    async def _load_model(self, model: str | None = None) -> dict[str, Any]:
        resolution_started = time.perf_counter()
        model = model or await self.resolve_model()
        address = self.settings.llm_base_url
        cached = self._model_cache.get(address)
        models = cached[1] if cached and time.monotonic() - cached[0] < 30 else None
        if models is None:
            models = await self.list_models()
        selected = next((item for item in models if item.get("key") == model), None)
        if selected is None or selected.get("type") not in {"llm", "vlm", "decision"}:
            raise LLMUnavailable(f"Configured language model '{model}' is unavailable")
        resolution_ms = int((time.perf_counter() - resolution_started) * 1000)
        if selected.get("status") == "loaded":
            result = {
                "ok": True,
                "model": model,
                "status": "loaded",
                "already_loaded": True,
                "model_resolution_ms": resolution_ms,
                "model_load_ms": 0,
                "runtime_load_ms": 0,
            }
            self.last_warmup = result
            return result

        load_started = time.perf_counter()
        try:
            async with httpx.AsyncClient(
                trust_env=False,timeout=self.settings.llm_timeout_seconds,
                transport=self.transport,
            ) as client:
                response = await client.post(
                    f"{address}/api/v1/models/load",
                    headers=self._headers(),
                    json={"model": model},
                )
                response.raise_for_status()
                payload = response.json()
        except (httpx.HTTPError, ValueError) as exc:
            detail = exc.response.text[:1000] if isinstance(exc, httpx.HTTPStatusError) else str(exc)
            raise LLMUnavailable(f"LM Studio model load failed: {detail}") from exc
        load_ms = int((time.perf_counter() - load_started) * 1000)
        runtime_load_ms = int(float(payload.get("load_time_seconds") or 0) * 1000)
        selected["status"] = "loaded"
        selected["loaded_instances"] = [
            {"id": payload.get("instance_id") or model}
        ]
        self._model_cache[address] = (time.monotonic(), models)
        result = {
            "ok": True,
            "model": model,
            "status": str(payload.get("status") or "loaded"),
            "already_loaded": False,
            "model_resolution_ms": resolution_ms,
            "model_load_ms": load_ms,
            "runtime_load_ms": runtime_load_ms,
            "instance_id": payload.get("instance_id"),
        }
        self.last_warmup = result
        return result

    async def warmup(self, model: str | None = None) -> dict[str, Any]:
        return await self.load_model(model)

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
        resolution_started = time.perf_counter()
        model = model or await self.resolve_model()
        resolution_ms = int((time.perf_counter() - resolution_started) * 1000)
        load = await self.load_model(model)
        body: dict[str, Any] = {
            "model": model,
            "messages": messages,
            "temperature": temperature,
            "tools": tools,
            "tool_choice": "auto",
        }
        if max_tokens is not None:
            body["max_tokens"] = max_tokens
        if reasoning_effort and model != self.settings.multimodal.vision_model:
            body["reasoning_effort"] = reasoning_effort
        inference_started = time.perf_counter()
        try:
            async with httpx.AsyncClient(
                trust_env=False,timeout=timeout_seconds or self.settings.llm_timeout_seconds,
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
                message["_timing"] = {
                    "model": model,
                    "model_resolution_ms": resolution_ms + int(load["model_resolution_ms"]),
                    "model_load_ms": int(load["model_load_ms"]),
                    "runtime_load_ms": int(load["runtime_load_ms"]),
                    "inference_ms": int((time.perf_counter() - inference_started) * 1000),
                    "model_was_loaded": bool(load["already_loaded"]),
                }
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
                "loaded_models": [item["key"] for item in loaded],
                "loaded": bool(selected_model and selected_model.get("status") == "loaded"),
                "last_warmup": self.last_warmup,
                "error": None,
            }
        except LLMUnavailable as exc:
            return {
                "available": False,
                "models": 0,
                "current_model": self.settings.llm_model,
                "current_model_status": "unavailable",
                "loaded": False,
                "last_warmup": self.last_warmup,
                "error": str(exc),
            }
