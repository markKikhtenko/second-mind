import asyncio
import io
import json
import re
import socket
import ssl
import zipfile
from datetime import UTC, datetime, timedelta
from unittest.mock import AsyncMock, MagicMock

import httpx
import pytest
from fastapi.testclient import TestClient

from second_mind import __version__, diagnostic_log
from second_mind import diagnostic_probes as probes
from second_mind.api import create_app
from second_mind.diagnostic_log import COMPONENTS, ErrorLog
from second_mind.diagnostic_report import archive, base_report, save_archive
from second_mind.diagnostics import integration_state, snapshot
from second_mind.schemas import MemoryCreate, TaskCreate

SECRET = "SYNTHETIC_PRIVATE_44"
TOKEN = "123456789:ABCDEF_SECRET_TEST_BOT_TOKEN_XYZ"
USER = "9899818877"


def check_zip(content):
    with zipfile.ZipFile(io.BytesIO(content)) as z:
        assert sorted(z.namelist()) == ["report.json", "summary.txt"]
        assert not z.testzip()
        for path in z.namelist():
            text = z.read(path).decode()
            for marker in (
                SECRET,
                TOKEN,
                USER,
                "Users",
                "Bearer",
                "access_token",
                "127.0.0.1",
                "password",
            ):
                assert marker not in text
        return json.loads(z.read("report.json")), z.read("summary.txt").decode()


def test_api_report_allowlist(container, monkeypatch):
    cfg = container.settings
    cfg.telegram_allowed_user_ids = [int(USER)]
    cfg.telegram_proxy_host = SECRET
    cfg.telegram_proxy_port = 8080
    cfg.telegram_proxy_mode = "http"
    cfg.llm_model = cfg.whisper_model = cfg.embedding_model = SECRET
    cfg.embedding_auto_index = False
    cfg.automatic_backups = False
    for key in (
        "telegram_proxy_username",
        "telegram_proxy_password",
        "llm_api_token",
        "google_refresh_token",
    ):
        container.secrets.set(key, SECRET)
    container.secrets.set("telegram_bot_token", TOKEN)
    folder = cfg.data_dir / "updates"
    folder.mkdir()
    (folder / "last-update.json").write_text(
        json.dumps(
            {
                "status": "rolled_back",
                "updated_at": SECRET,
                "to_version": SECRET,
                "from_version": "0.10.4",
                "error": TOKEN,
                "backup_dir": rf"C:\Users\{SECRET}",
                "access_token": SECRET,
            }
        )
    )
    container.updates._state.update(error=SECRET, download={"path": SECRET})
    container.llm.last_warmup = {"model": SECRET, "model_load_ms": 3, "runtime_load_ms": SECRET}
    container.speech._error = SECRET
    network = AsyncMock(side_effect=AssertionError)
    monkeypatch.setattr(probes, "telegram_network", network)
    container.telegram.test_connection = container.telegram.start = network
    requests = []

    def handler(request):
        requests.append((request.method, request.url.path))
        raise httpx.ConnectError(SECRET)

    container.llm.transport = httpx.MockTransport(handler)
    with TestClient(create_app(container)) as client:
        before = cfg.model_dump()

        async def seed():
            await container.tasks.create(TaskCreate(title=SECRET))
            await container.memories.create(MemoryCreate(content=SECRET))
            await container.telegram_outbox.enqueue(USER, USER, SECRET)
            await container.inbox.enqueue("telegram", USER, USER, {"text": SECRET})
            for _ in range(2):
                await container.logs.add(
                    SECRET, "chat", "failed", 42, dict(error=TOKEN, prompt=SECRET, answer=SECRET)
                )
            await container.logs.add(SECRET, "chat", "completed", 45, dict(path=SECRET))
            await container.db.execute(
                "UPDATE execution_log SET created_at='2000-01-01' WHERE status='completed'"
            )

        asyncio.run(seed())
        log = container.logs.errors
        with log.path.open("a", encoding="utf-8") as file:
            file.write('{"corrupt":\n')
            file.write(
                json.dumps(
                    dict(
                        time=datetime.now(UTC).isoformat(),
                        component=SECRET,
                        level="error",
                        code="failed",
                        operation_id=USER,
                    )
                )
                + "\n"
            )
        params = dict(minutes=15, desktop_version=__version__, qt_version=SECRET)
        result = client.post("/api/diagnostics/check", params=params).json()
        checks = result["components"]
        assert set(checks) == set(COMPONENTS)
        assert checks["telegram"]["state"] == checks["backup"]["state"] == "disabled"
        assert checks["runtime"]["code"] == "connection"
        assert checks["telegram"]["unsent"] == checks["telegram"]["inbox"] == 1
        assert checks["desktop"]["state"] == checks["sqlite"]["state"] == "ok"
        assert checks["mcp"]["state"] == "unset"
        assert result["requests"]["total"] == 2
        response = client.post("/api/diagnostics/report", params=params)
        report, summary = check_zip(response.content)
        assert "Нет соединения" in summary and "Telegram" not in summary
        assert report["update"]["status"] == "rolled_back"
        assert report["migrations"]["missing"] == []
        assert report["loading"]["model_load_ms"] == 3
        assert report["errors"] and report["minutes"] == 15
        assert report["index"]["indexed"] == 0 and report["queues"]["outbox"] == 1
        assert report["libraries"]["sqlite"]
        assert cfg.model_dump() == before
        network.assert_not_called()
        get_me = AsyncMock(return_value={"username": SECRET, "id": USER})
        container.telegram.test_connection = get_me
        assert client.post("/api/telegram/test").status_code == 200
        get_me.assert_awaited_once()
        network.assert_not_called()
        assert requests == [("GET", "/api/v1/models")] * 2
        assert SECRET not in log.path.read_text().split('{"corrupt"')[0]
        errors = client.get("/api/diagnostics/errors?minutes=60&component=llm&level=error").json()
        assert len(errors) == 1 and errors[0]["count"] == 2
        assert errors[0]["action"] and errors[0]["cause"]
        assert client.get("/api/diagnostics/errors?minutes=10").status_code == 422
        assert client.post("/api/diagnostics/report?minutes=0").status_code == 422

        def loaded(request):
            if request.method == "GET":
                return httpx.Response(200, json={"models": [dict(key=SECRET, status="loaded")]})
            return httpx.Response(
                200,
                json={
                    "choices": [{"message": {"content": SECRET}}],
                    "usage": {"total_tokens": 12, "private": SECRET},
                },
            )

        container.llm.transport = httpx.MockTransport(loaded)
        assert client.post("/api/diagnostics/generate").json()["total_tokens"] == 12
        container.last_diagnostic_tests["generation"].update(
            raw_response=SECRET, prompt_tokens=TOKEN
        )
        container.last_diagnostic_tests["get_me"]["id"] = USER
        report, _ = check_zip(client.post("/api/diagnostics/report").content)
        assert report["explicit_tests"]["get_me"]["state"] == "ok"
        assert report["explicit_tests"]["generation"]["total_tokens"] == 12


@pytest.mark.parametrize(
    ("payload", "key", "expected"),
    [
        ({"models": []}, "a", "missing"),
        ({"models": [{"key": "a"}]}, "a", "unloaded"),
        ({"models": [{"key": "a", "type": "embedding"}]}, "a", "identifier"),
        ({"models": [{"key": "a"}]}, "b", "identifier"),
        ({"models": [{"key": "a", "status": "loading"}]}, "a", "loading"),
        ({"models": [{}]}, "a", "invalid_api"),
        ({"unexpected": SECRET}, None, "invalid_api"),
    ],
)
async def test_runtime_never_loads(container, payload, key, expected):
    container.settings.llm_model = key
    calls = []

    def handler(request):
        calls.append(request.method)
        return httpx.Response(200, json=payload)

    container.llm.transport = httpx.MockTransport(handler)
    result = await probes.test_generation(container)
    assert result["code"] == expected
    assert calls == ["GET"] and not container.llm._model_cache


async def test_runtime_connection_failures(container):
    container.settings.llm_base_url = "http://localhost:99999"
    assert (await probes.runtime_checks(container))["runtime"]["code"] == "address"
    container.settings.llm_base_url = "http://localhost:1234"
    for exception, code in [
        (httpx.ReadTimeout(""), "timeout"),
        (httpx.ConnectError(""), "connection"),
    ]:
        container.llm.transport = httpx.MockTransport(AsyncMock(side_effect=exception))
        assert (await probes.runtime_checks(container))["runtime"]["code"] == code
    container.llm.transport = httpx.MockTransport(
        lambda r: (
            httpx.Response(404)
            if r.url.path.startswith("/api")
            else httpx.Response(200, json={"data": [{"id": "a"}]})
        )
    )
    assert (await probes.test_generation(container))["code"] == "unknown_load"


@pytest.mark.parametrize(
    ("status", "payload", "code"),
    [
        (500, {"error": "out of memory"}, "resources"),
        (500, {"error": SECRET}, "generation"),
        (200, {"bad": SECRET}, "invalid_api"),
        (
            200,
            {
                "choices": [{"message": {"content": SECRET}}],
                "usage": {"completion_tokens": 8, "other": SECRET},
            },
            None,
        ),
    ],
)
async def test_explicit_generation(container, status, payload, code):
    calls = []

    def handler(request):
        calls.append(request.url.path)
        if request.method == "GET":
            return httpx.Response(200, json={"models": [{"key": "a", "status": "loaded"}]})
        return httpx.Response(status, json=payload)

    container.llm.transport = httpx.MockTransport(handler)
    result = await probes.test_generation(container)
    assert calls == ["/api/v1/models", "/v1/chat/completions"]
    assert result.get("code") == code and SECRET not in str(result)
    if not code:
        assert result["completion_tokens"] == 8 and result["effective_tokens_per_second"] > 0
        assert result["elapsed_ms"] >= 0


async def test_telegram_dns_tls_proxy_and_polling(container, monkeypatch):
    gateway = container.telegram
    container.settings.telegram_enabled = True
    container.secrets.set("telegram_bot_token", TOKEN)
    dns = AsyncMock(side_effect=socket.gaierror())
    monkeypatch.setattr(asyncio.get_running_loop(), "getaddrinfo", dns)
    assert (await probes.telegram_check(container))["code"] == "dns"
    dns.side_effect = None
    session = MagicMock()
    session.close = AsyncMock()
    session.create_session = AsyncMock(side_effect=ssl.SSLError())
    factory = MagicMock(return_value=session)
    monkeypatch.setattr(probes, "AiohttpSession", factory)
    assert (await probes.telegram_check(container))["code"] == "tls"
    container.settings.telegram_proxy_host = "proxy.invalid"
    container.settings.telegram_proxy_port = 8080
    container.settings.telegram_proxy_mode = "http"
    session.create_session.side_effect = ConnectionRefusedError()
    assert (await probes.telegram_check(container))["code"] == "proxy"
    assert dns.call_args.args[0] == "proxy.invalid"
    session.create_session.side_effect = None
    client = MagicMock()
    client.get.return_value.__aenter__.return_value.status = 302
    session.create_session.return_value = client
    assert (await probes.telegram_check(container))["code"] == "polling"
    assert gateway.task is None and gateway.bot is None
    assert factory.call_args.kwargs["proxy"] == "http://proxy.invalid:8080"
    assert client.get.call_args.args == ("https://api.telegram.org/",)


async def test_journal_window_and_rotation(tmp_path, monkeypatch):
    log = ErrorLog(tmp_path)
    await log.record("core", "failed", "critical")
    item = json.loads(log.path.read_text())
    item["time"] = (datetime.now(UTC) - timedelta(minutes=30)).isoformat()
    log.path.write_text(json.dumps(item) + "\n")
    assert not await log.groups(15)
    assert (await log.groups(60))[0]["count"] == 1
    monkeypatch.setattr(diagnostic_log, "MAX_BYTES", 512)
    for _ in range(25):
        await log.record("telegram", "delivery", "warning")
    files = list(log.path.parent.iterdir())
    assert len(files) == 4 and all(p.stat().st_size <= 512 for p in files)
    assert 1 < (await log.groups(10080))[0]["count"] < 25


async def test_disabled_integrations_missing_ocr_and_failed_database(container, monkeypatch):
    assert integration_state([dict(state="disabled", enabled=0)]) == {"state": "disabled"}
    monkeypatch.setattr("second_mind.diagnostics.ocr_info", MagicMock(side_effect=ImportError))
    container.llm.transport = httpx.MockTransport(
        lambda r: httpx.Response(200, json={"models": []})
    )
    container.db.fetch_all = AsyncMock(side_effect=OSError(SECRET))
    result = await snapshot(container, 60)
    assert result["components"]["sqlite"]["state"] == "error"
    assert result["components"]["ocr"]["state"] == "offline"
    check_zip(archive(result))


def test_limited_desktop_report(tmp_path):
    result = base_report(tmp_path, 1440, __version__, limited=True)
    file = save_archive(tmp_path, archive(result))
    assert re.fullmatch(r"SecondMind-Diagnostics-\d{8}-\d{6}\.zip", file.name)
    report, text = check_zip(file.read_bytes())
    assert "Ограниченный" in text
    assert report["limited"] and report["components"]["core"]["state"] == "offline"
    assert not (tmp_path / "second-mind.db").exists()
