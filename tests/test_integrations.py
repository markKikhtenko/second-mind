from __future__ import annotations

import asyncio
import sqlite3
from datetime import UTC, datetime, timedelta
from urllib.parse import parse_qs, urlsplit

import httpx
import pytest

from second_mind.container import Container
from second_mind.tools import ToolContext


@pytest.mark.asyncio
async def test_google_oauth_loopback_pkce_and_credential_storage(
    container: Container,
) -> None:
    await container.db.initialize()
    await container.integrations.initialize()
    oauth = container.integrations.oauth
    await oauth.configure_client(
        "google-calendar",
        "desktop-client.apps.googleusercontent.com",
        "desktop-secret",
        ["scope.read"],
    )

    def token_handler(request: httpx.Request) -> httpx.Response:
        assert request.url.path == "/token"
        body = request.content.decode("utf-8")
        assert "code_verifier=" in body
        assert "authorization_code" in body
        return httpx.Response(
            200,
            json={
                "access_token": "access-value-never-in-sqlite",
                "refresh_token": "refresh-value-never-in-sqlite",
                "expires_in": 3600,
                "scope": "scope.read",
                "token_type": "Bearer",
            },
        )

    transport = httpx.MockTransport(token_handler)
    oauth.token_endpoint = "https://oauth.test/token"
    oauth.http_client_factory = lambda **kwargs: httpx.AsyncClient(
        transport=transport, **kwargs
    )
    started = await oauth.start_google_authorization("google-calendar")
    authorization = urlsplit(started["authorization_url"])
    parameters = parse_qs(authorization.query)
    assert parameters["code_challenge_method"] == ["S256"]
    assert parameters["state"]
    assert parameters["redirect_uri"] == [started["redirect_uri"]]
    assert "code_challenge" in parameters

    async with httpx.AsyncClient() as client:
        response = await client.get(
            started["redirect_uri"],
            params={"state": parameters["state"][0], "code": "authorization-code"},
        )
    assert response.status_code == 200
    for _ in range(20):
        session = await oauth.session_status(started["session_id"])
        if session["status"] == "authorized":
            break
        await asyncio.sleep(0.01)
    assert session["status"] == "authorized"
    assert container.secrets.get("oauth.google-calendar.refresh_token") == (
        "refresh-value-never-in-sqlite"
    )

    connection = sqlite3.connect(container.settings.database_path)
    dump = "\n".join(connection.iterdump())
    connection.close()
    assert "access-value-never-in-sqlite" not in dump
    assert "refresh-value-never-in-sqlite" not in dump
    assert "desktop-secret" not in dump
    await oauth.close()


@pytest.mark.asyncio
async def test_calendar_mutation_uses_backend_policy_and_deterministic_dates(
    container: Container,
) -> None:
    await container.db.initialize()
    await container.agent_engine.initialize()
    await container.integrations.initialize()
    await container.integrations.configure_google(
        {
            "client_id": "desktop-client.apps.googleusercontent.com",
            "client_secret": "secret",
            "read": True,
            "write": True,
            "timezone": "Europe/Moscow",
            "calendar_ids": ["primary"],
            "default_event_duration_minutes": None,
            "workday_start": "09:00",
            "workday_end": "18:00",
        }
    )
    container.secrets.set("oauth.google-calendar.access_token", "access")
    container.secrets.set("oauth.google-calendar.refresh_token", "refresh")
    container.secrets.set(
        "oauth.google-calendar.expires_at",
        (datetime.now(UTC) + timedelta(hours=1)).isoformat(),
    )
    await container.db.execute(
        "UPDATE oauth_clients SET status='authorized' WHERE integration_id='google-calendar'"
    )
    await container.integrations.set_google_enabled(True)

    received: dict[str, object] = {}

    async def create_event(
        calendar_id: str,
        event: dict[str, object],
        *,
        idempotency_key: str,
        send_updates: str = "none",
    ) -> dict[str, object]:
        received.update(
            {
                "calendar_id": calendar_id,
                "event": event,
                "idempotency_key": idempotency_key,
                "send_updates": send_updates,
            }
        )
        return {"id": "confirmed-by-google", **event}

    container.integrations.google.create_event = create_event  # type: ignore[method-assign]
    arguments = {
        "summary": "Тренировка",
        "calendar_id": "primary",
        "start_expression": "в воскресенье в 11:00",
        "duration_minutes": 60,
        "idempotency_key": "telegram-update-123",
    }
    context = ToolContext(
        transport="telegram",
        user_id="42",
        agent_id="calendar",
        reference_datetime=datetime.fromisoformat("2026-12-12T10:00:00+03:00"),
    )
    pending = await container.tools.execute(
        "integration__google_calendar__create_event", arguments, context
    )
    assert pending["requires_confirmation"] is True
    assert received == {}

    await container.agent_engine.set_tool_policy(
        "calendar", "integration__google_calendar__create_event", "auto"
    )
    completed = await container.tools.execute(
        "integration__google_calendar__create_event", arguments, context
    )
    assert completed["ok"] is True, completed
    assert completed["event"]["id"] == "confirmed-by-google"
    event = received["event"]
    assert isinstance(event, dict)
    assert event["start"]["dateTime"] == "2026-12-13T11:00:00+03:00"
    assert event["end"]["dateTime"] == "2026-12-13T12:00:00+03:00"
    assert received["send_updates"] == "none"

    replayed = await container.tools.execute(
        "integration__google_calendar__create_event", arguments, context
    )
    assert replayed["ok"] is True
    assert replayed["replayed"] is True


@pytest.mark.asyncio
async def test_calendar_requires_explicit_duration(container: Container) -> None:
    await container.db.initialize()
    await container.integrations.initialize()
    integration = await container.integrations.get_integration("google-calendar")
    assert integration is not None
    integration["config"].update(
        {"timezone": "Europe/Moscow", "default_event_duration_minutes": None}
    )
    with pytest.raises(ValueError, match="duration"):
        container.integrations._event_payload(
            {
                "summary": "Встреча",
                "start_expression": "завтра в 10:00",
            },
            integration,
            datetime.fromisoformat("2026-12-12T10:00:00+03:00"),
        )
