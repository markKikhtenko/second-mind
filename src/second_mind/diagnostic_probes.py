"""Bounded network checks. No warmup, indexing, bot startup or message delivery."""

import asyncio
import math
import socket
import ssl
import time
from urllib.parse import urlsplit

import aiohttp
import httpx
from aiogram.client.session.aiohttp import AiohttpSession

from .vision import supports


def failure_code(exc, *, generation=False):
    for _ in range(5):
        if isinstance(exc, (httpx.HTTPError, TimeoutError)) or not exc.__cause__:
            break
        exc = exc.__cause__
    if isinstance(exc, (TimeoutError, httpx.TimeoutException)):
        return "timeout"
    if isinstance(exc, (httpx.ConnectError, httpx.NetworkError, ConnectionError)):
        return "connection"
    if isinstance(exc, (httpx.InvalidURL, httpx.UnsupportedProtocol)):
        return "address"
    if isinstance(exc, httpx.HTTPStatusError):
        response = exc.response
        if response.status_code in (401, 403):
            return "access"
        if response.status_code in (408, 504):
            return "timeout"
        detail = response.text[:2000].casefold()
        if response.status_code == 507 or any(
            s in detail
            for s in (
                "out of memory",
                "insufficient memory",
                "not enough memory",
                "insufficient_vram",
            )
        ):
            return "resources"
        if generation:
            if "not loaded" in detail:
                return "unloaded"
            if "invalid model" in detail or "model_not_found" in detail:
                return "identifier"
            return "generation"
        if response.status_code in (404, 405):
            return "address"
    if isinstance(exc, (ValueError, KeyError, TypeError, IndexError, httpx.HTTPError)):
        return "invalid_api"
    return "generation" if generation else "probe"


async def catalogue(provider, address):
    # A separate read avoids changing provider selection/cache. OpenAI-compatible
    # inventories can include just-in-time models and do not prove residency.
    try:
        try:
            url = urlsplit(provider._base_url(address))
            if url.port == 0:
                return "address", []
        except (RuntimeError, ValueError):
            return "address", []
        async with (
            asyncio.timeout(8),
            httpx.AsyncClient(
                timeout=5,
                transport=provider.transport,
                trust_env=False,
                headers=provider._headers(),
            ) as client,
        ):
            response = await client.get(address + "/api/v1/models")
            fallback = response.status_code in (404, 405)
            if fallback:
                response = await client.get(address + "/v1/models")
            response.raise_for_status()
            raw = response.json()["data" if fallback else "models"]
            if not isinstance(raw, list):
                raise ValueError
            models = []
            for item in raw:
                if not isinstance(item, dict) or not isinstance(
                    item.get("key") or item.get("id"), str
                ):
                    raise ValueError
                if "loaded_instances" in item and not isinstance(item["loaded_instances"], list):
                    raise ValueError
                if fallback:
                    item = dict(item, type=provider._openai_model_type(item["id"]))
                model = provider._normalize_model(item)
                if fallback:
                    model["status"] = "unknown"
                models.append(model)
            return None, models
    except Exception as exc:
        return failure_code(exc), []


def model_check(catalog, key, kind):
    code, models = catalog
    if not key and kind != "llm":
        return {"state": "unset"}, None
    if code:
        return {"state": "offline", "code": code}, None
    candidates = [
        m
        for m in models
        if (
            supports(m)
            if kind == "vision"
            else m["type"] == "embedding"
            if kind == "embedding"
            else m["type"] in ("llm", "vlm")
        )
    ]
    if not candidates:
        wrong_kind = any(m["key"] == key for m in models)
        return {
            "state": "error" if wrong_kind else "offline",
            "code": "identifier" if wrong_kind else "missing",
        }, None
    if key:
        selected = next((m for m in candidates if m["key"] == key), None)
        if selected is None:
            return {"state": "error", "code": "identifier"}, None
    else:
        selected = next((m for m in candidates if m["status"] == "loaded"), candidates[0])
    state = selected["status"]
    if state == "loaded":
        return {"state": "ok"}, selected["key"]
    if state == "unavailable":
        return {"state": "error", "code": "failed"}, None
    return {
        "state": "warning",
        "code": {"unknown": "unknown_load", "loading": "loading"}.get(state, "unloaded"),
    }, None


async def runtime_checks(core, *, include_embedding=True):
    cfg = core.settings
    primary = cfg.llm_base_url
    addresses = [primary]
    if include_embedding and cfg.embedding_model and cfg.effective_embedding_base_url != primary:
        addresses.append(cfg.effective_embedding_base_url)
    catalogs = await asyncio.gather(*(catalogue(core.llm, address) for address in addresses))
    code, models = catalogs[0]
    checks = {
        "runtime": {"state": "offline" if code == "connection" else "error", "code": code}
        if code
        else {
            "state": "ok",
            "models": len(models),
            "loaded": sum(m["status"] == "loaded" for m in models),
        }
    }
    checks["llm"], _ = model_check(catalogs[0], cfg.llm_model, "llm")
    checks["vision"], _ = model_check(catalogs[0], cfg.multimodal.vision_model, "vision")
    if include_embedding:
        checks["embedding"], _ = model_check(catalogs[-1], cfg.embedding_model, "embedding")
    return checks


async def test_generation(core):
    if core.model_lock.locked():
        return {"state": "warning", "code": "busy"}
    async with core.model_lock:
        provider = core.llm
        address = core.settings.llm_base_url
        result, model = model_check(
            await catalogue(provider, address), core.settings.llm_model, "llm"
        )
        if not model:
            return result
        started = time.perf_counter()
        try:
            async with (
                asyncio.timeout(min(core.settings.llm_timeout_seconds, 60)),
                httpx.AsyncClient(
                    timeout=60, transport=provider.transport, trust_env=False
                ) as client,
            ):
                response = await client.post(
                    address + "/v1/chat/completions",
                    headers=provider._headers(),
                    json={
                        "model": model,
                        "messages": [{"role": "user", "content": "Reply with OK."}],
                        "max_tokens": 32,
                        "temperature": 0,
                    },
                )
                response.raise_for_status()
                payload = response.json()
                content = payload["choices"][0]["message"]["content"]
                elapsed = time.perf_counter() - started
                result["elapsed_ms"] = round(elapsed * 1000, 2)
                if not isinstance(content, str):
                    raise ValueError
                if not content.strip():
                    return dict(result, state="error", code="generation")
                usage = payload.get("usage")
                for key in ("prompt_tokens", "completion_tokens", "total_tokens"):
                    if (
                        isinstance(usage, dict)
                        and type(usage.get(key)) is int
                        and 0 <= usage[key] <= 10**9
                    ):
                        result[key] = usage[key]
                stats = payload.get("stats")
                speed = stats.get("tokens_per_second") if isinstance(stats, dict) else None
                if type(speed) in (float, int) and 0 < speed < 10**9 and math.isfinite(speed):
                    result["tokens_per_second"] = round(speed, 2)
                elif elapsed and "completion_tokens" in result:
                    result["effective_tokens_per_second"] = round(
                        result["completion_tokens"] / elapsed, 2
                    )
                return result
        except Exception as exc:
            return {
                "state": "error",
                "code": failure_code(exc, generation=True),
                "elapsed_ms": round((time.perf_counter() - started) * 1000, 2),
            }


async def telegram_network(gateway):
    proxy = gateway.settings.telegram_proxy_mode != "direct"
    result = dict(
        dns="unknown", tls="unknown", api="unknown", proxy="unknown" if proxy else "disabled"
    )
    stage = "dns"
    session = None
    try:
        async with asyncio.timeout(8):
            # With a proxy resolve only the proxy host, never bypass its DNS policy.
            host = gateway.settings.telegram_proxy_host if proxy else "api.telegram.org"
            port = gateway.settings.telegram_proxy_port if proxy else 443
            await asyncio.get_running_loop().getaddrinfo(host, port, type=socket.SOCK_STREAM)
            result["dns"] = "ok"
            stage = "proxy" if proxy else "api"
            session = AiohttpSession(proxy=gateway._proxy_url())
            client = await session.create_session()
            async with client.get("https://api.telegram.org/", allow_redirects=False) as response:
                if proxy:
                    result["proxy"] = "ok"
                result["tls"] = "ok"
                stage = "api"
                if 200 <= response.status < 400:
                    result["api"] = "ok"
                    return result
    except (ssl.SSLError, aiohttp.ClientSSLError):
        stage = "tls"
    except (TimeoutError, OSError, aiohttp.ClientError, RuntimeError, ValueError):
        pass
    finally:
        if session:
            await session.close()
    result[stage] = "offline"
    result["code"] = stage if stage != "api" else "connection"
    return result


async def telegram_check(core):
    state = await asyncio.to_thread(core.telegram.status)
    result = dict(polling=state["running"], configured=state["configured"])
    if not state["enabled"]:
        return dict(result, state="disabled")
    result.update(await telegram_network(core.telegram))
    if "code" in result:
        return dict(result, state="offline")
    if not state["configured"]:
        return dict(result, state="unset")
    if not state["running"]:
        return dict(result, state="warning", code="polling")
    if not state["api_available"]:
        return dict(result, state="warning", code="connection")
    return dict(result, state="ok")
