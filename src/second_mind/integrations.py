from __future__ import annotations

import asyncio
import json
import time
import uuid
from datetime import UTC, date, datetime, timedelta
from datetime import time as datetime_time
from typing import Any
from zoneinfo import ZoneInfo, ZoneInfoNotFoundError

from .config import AppSettings, SecretStore
from .date_resolver import DateResolver
from .db import Database
from .google_calendar import GOOGLE_CALENDAR_INTEGRATION_ID, GoogleCalendarProvider
from .mcp_client import MCPClientManager
from .oauth import OAuthManager

GOOGLE_SCOPES = {
    "calendar_list": "https://www.googleapis.com/auth/calendar.calendarlist.readonly",
    "events_read": "https://www.googleapis.com/auth/calendar.events.readonly",
    "events_write": "https://www.googleapis.com/auth/calendar.events",
    "free_busy": "https://www.googleapis.com/auth/calendar.freebusy",
}

GOOGLE_TOOL_DEFINITIONS: tuple[dict[str, Any], ...] = (
    {
        "id": "integration__google_calendar__list_calendars",
        "remote_name": "list_calendars",
        "display_name": "Список календарей Google",
        "description": "Получить доступные календари пользователя",
        "operation_type": "read",
    },
    {
        "id": "integration__google_calendar__list_events",
        "remote_name": "list_calendar_events",
        "display_name": "События календаря",
        "description": "Получить события за детерминированный период",
        "operation_type": "read",
    },
    {
        "id": "integration__google_calendar__search_events",
        "remote_name": "search_calendar_events",
        "display_name": "Поиск событий",
        "description": "Найти существующие события по человеческому запросу",
        "operation_type": "read",
    },
    {
        "id": "integration__google_calendar__get_event",
        "remote_name": "get_calendar_event",
        "display_name": "Карточка события",
        "description": "Получить актуальное событие по найденному идентификатору",
        "operation_type": "read",
    },
    {
        "id": "integration__google_calendar__create_event",
        "remote_name": "create_calendar_event",
        "display_name": "Создание события",
        "description": "Создать событие без произвольного выбора времени или длительности",
        "operation_type": "write",
    },
    {
        "id": "integration__google_calendar__update_event",
        "remote_name": "update_calendar_event",
        "display_name": "Изменение события",
        "description": "Изменить найденное событие с контролем конфликтов",
        "operation_type": "write",
    },
    {
        "id": "integration__google_calendar__delete_event",
        "remote_name": "delete_calendar_event",
        "display_name": "Удаление события",
        "description": "Удалить найденное событие после backend-проверки полномочий",
        "operation_type": "write",
    },
    {
        "id": "integration__google_calendar__free_busy",
        "remote_name": "get_free_busy",
        "display_name": "Занятость календарей",
        "description": "Получить фактические интервалы занятости",
        "operation_type": "read",
    },
    {
        "id": "integration__google_calendar__available_slots",
        "remote_name": "find_available_slots",
        "display_name": "Свободные интервалы",
        "description": "Рассчитать свободные интервалы детерминированным backend",
        "operation_type": "read",
    },
)


def utcnow() -> str:
    return datetime.now(UTC).isoformat()


def _json(value: Any) -> str:
    return json.dumps(value, ensure_ascii=False, default=str)


def _decoded_integration(row: dict[str, Any]) -> dict[str, Any]:
    result = dict(row)
    for field in (
        "config_json",
        "permissions_json",
        "timeouts_json",
        "retry_policy_json",
        "metrics_json",
    ):
        result[field.removesuffix("_json")] = json.loads(result.pop(field) or "{}")
    result["enabled"] = bool(result["enabled"])
    return result


def _redact(value: Any) -> Any:
    if isinstance(value, dict):
        return {
            key: (
                "***"
                if any(
                    marker in str(key).casefold()
                    for marker in ("token", "secret", "password", "authorization", "api_key")
                )
                else _redact(item)
            )
            for key, item in value.items()
        }
    if isinstance(value, list):
        return [_redact(item) for item in value]
    return value


class IntegrationManager:
    def __init__(
        self,
        db: Database,
        settings: AppSettings,
        secrets_store: SecretStore,
    ) -> None:
        self.db = db
        self.settings = settings
        self.secrets = secrets_store
        self.oauth = OAuthManager(db, secrets_store)
        self.google = GoogleCalendarProvider(db, self.oauth)
        self.mcp = MCPClientManager(db, secrets_store)
        self.date_resolver = DateResolver()
        self.tool_registry: Any | None = None
        self.agent_engine: Any | None = None
        self._sync_task: asyncio.Task[None] | None = None
        self._mcp_start_task: asyncio.Task[None] | None = None
        self._stop = asyncio.Event()
        self.mcp.on_tools_changed = self.sync_external_tools

    def attach(self, tool_registry: Any, agent_engine: Any) -> None:
        self.tool_registry = tool_registry
        self.agent_engine = agent_engine

    async def initialize(self) -> None:
        await self._ensure_google()
        await self.sync_external_tools()

    async def start(self) -> None:
        await self.initialize()
        self._mcp_start_task = asyncio.create_task(
            self.mcp.start(), name="integration-mcp-reconnect"
        )
        self._stop.clear()
        self._sync_task = asyncio.create_task(
            self._sync_loop(), name="integration-calendar-sync"
        )

    async def stop(self) -> None:
        self._stop.set()
        if self._sync_task:
            self._sync_task.cancel()
            await asyncio.gather(self._sync_task, return_exceptions=True)
            self._sync_task = None
        if self._mcp_start_task and not self._mcp_start_task.done():
            self._mcp_start_task.cancel()
            await asyncio.gather(self._mcp_start_task, return_exceptions=True)
        self._mcp_start_task = None
        await self.mcp.close()
        await self.oauth.close()

    async def _ensure_google(self) -> None:
        now = utcnow()
        await self.db.execute(
            """INSERT OR IGNORE INTO integrations(
                id,provider,name,description,integration_type,state,auth_method,enabled,
                config_json,permissions_json,timeouts_json,retry_policy_json,metrics_json,
                created_at,updated_at
            ) VALUES(?,?,?,?,?,?,?,?,?,?,?,?,?,?,?)""",
            (
                GOOGLE_CALENDAR_INTEGRATION_ID,
                "google_calendar",
                "Google Calendar",
                "События, расписание, занятость и свободные интервалы",
                "calendar",
                "not_configured",
                "oauth2_pkce",
                0,
                _json(
                    {
                        "timezone": None,
                        "calendar_ids": ["primary"],
                        "sync_interval_minutes": 15,
                        "cache_freshness_minutes": 15,
                        "default_event_duration_minutes": None,
                        "workday_start": None,
                        "workday_end": None,
                    }
                ),
                _json({"read": False, "write": False}),
                _json({"request_seconds": 30}),
                _json({"max_attempts": 3, "base_delay_seconds": 0.5}),
                _json({"requests": 0, "successes": 0, "failures": 0, "duration_ms": 0}),
                now,
                now,
            ),
        )
        for definition in GOOGLE_TOOL_DEFINITIONS:
            await self.db.execute(
                """INSERT OR IGNORE INTO integration_tools(
                    id,integration_id,remote_name,display_name,description,
                    input_schema_json,output_schema_json,operation_type,enabled,
                    available,metadata_json,updated_at
                ) VALUES(?,?,?,?,?,?,?,?,0,0,'{}',?)""",
                (
                    definition["id"],
                    GOOGLE_CALENDAR_INTEGRATION_ID,
                    definition["remote_name"],
                    definition["display_name"],
                    definition["description"],
                    "{}",
                    "{}",
                    definition["operation_type"],
                    now,
                ),
            )

    async def list_integrations(self) -> list[dict[str, Any]]:
        rows = await self.db.fetch_all("SELECT * FROM integrations ORDER BY name COLLATE NOCASE")
        result: list[dict[str, Any]] = []
        for row in rows:
            item = _decoded_integration(row)
            counts = await self.db.fetch_one(
                """SELECT COUNT(*) AS tool_count,SUM(enabled) AS enabled_tools,
                SUM(available) AS available_tools FROM integration_tools
                WHERE integration_id=?""",
                (item["id"],),
            )
            item.update(
                {
                    "tool_count": int((counts or {}).get("tool_count") or 0),
                    "enabled_tools": int((counts or {}).get("enabled_tools") or 0),
                    "available_tools": int((counts or {}).get("available_tools") or 0),
                }
            )
            if item["id"] == GOOGLE_CALENDAR_INTEGRATION_ID:
                item["oauth"] = await self.oauth.status(item["id"])
                if item["oauth"].get("authorized") and item["state"] == "authorization_required":
                    item["state"] = "connected" if item["enabled"] else "disabled"
            result.append(item)
        return result

    async def get_integration(self, integration_id: str) -> dict[str, Any] | None:
        return next(
            (item for item in await self.list_integrations() if item["id"] == integration_id),
            None,
        )

    async def configure_google(self, payload: dict[str, Any]) -> dict[str, Any]:
        integration = await self.get_integration(GOOGLE_CALENDAR_INTEGRATION_ID)
        if not integration:
            await self._ensure_google()
            integration = await self.get_integration(GOOGLE_CALENDAR_INTEGRATION_ID)
        assert integration is not None
        permissions = {
            "read": bool(payload.get("read", integration["permissions"].get("read", False))),
            "write": bool(payload.get("write", integration["permissions"].get("write", False))),
        }
        if not permissions["read"] and not permissions["write"]:
            raise ValueError("Enable at least read or write calendar permission")
        config = dict(integration["config"])
        for key in (
            "timezone",
            "calendar_ids",
            "sync_interval_minutes",
            "cache_freshness_minutes",
            "default_event_duration_minutes",
            "workday_start",
            "workday_end",
        ):
            if key in payload:
                config[key] = payload[key]
        timezone = str(config.get("timezone") or "").strip()
        if not timezone:
            raise ValueError("Select an IANA timezone, for example Europe/Moscow")
        try:
            ZoneInfo(timezone)
        except ZoneInfoNotFoundError as exc:
            raise ValueError(f"Unknown IANA timezone: {timezone}") from exc
        config["timezone"] = timezone
        config["sync_interval_minutes"] = max(
            1, min(1440, int(config.get("sync_interval_minutes") or 15))
        )
        config["cache_freshness_minutes"] = max(
            1, min(1440, int(config.get("cache_freshness_minutes") or 15))
        )
        if config.get("default_event_duration_minutes") is not None:
            config["default_event_duration_minutes"] = max(
                1, min(1440, int(config["default_event_duration_minutes"]))
            )
        scopes = [GOOGLE_SCOPES["calendar_list"]]
        if permissions["write"]:
            scopes.append(GOOGLE_SCOPES["events_write"])
        elif permissions["read"]:
            scopes.append(GOOGLE_SCOPES["events_read"])
        if permissions["read"]:
            scopes.append(GOOGLE_SCOPES["free_busy"])
        oauth_status = await self.oauth.configure_client(
            GOOGLE_CALENDAR_INTEGRATION_ID,
            str(payload.get("client_id") or integration.get("oauth", {}).get("client_id") or ""),
            payload.get("client_secret"),
            scopes,
        )
        await self.db.execute(
            """UPDATE integrations SET config_json=?,permissions_json=?,state=?,
            last_error=NULL,updated_at=? WHERE id=?""",
            (
                _json(config),
                _json(permissions),
                (
                    "connected"
                    if oauth_status.get("authorized") and integration["enabled"]
                    else "disabled"
                    if oauth_status.get("authorized")
                    else "authorization_required"
                ),
                utcnow(),
                GOOGLE_CALENDAR_INTEGRATION_ID,
            ),
        )
        await self._update_google_tool_availability()
        return (await self.get_integration(GOOGLE_CALENDAR_INTEGRATION_ID)) or {}

    async def begin_google_oauth(self) -> dict[str, Any]:
        return await self.oauth.start_google_authorization(
            GOOGLE_CALENDAR_INTEGRATION_ID
        )

    async def oauth_session_status(self, session_id: str) -> dict[str, Any]:
        status = await self.oauth.session_status(session_id)
        if status["status"] == "authorized":
            integration = await self.get_integration(GOOGLE_CALENDAR_INTEGRATION_ID)
            await self.db.execute(
                "UPDATE integrations SET state=?,last_error=NULL,updated_at=? WHERE id=?",
                (
                    "connected" if integration and integration["enabled"] else "disabled",
                    utcnow(),
                    GOOGLE_CALENDAR_INTEGRATION_ID,
                ),
            )
            await self._update_google_tool_availability()
        return status

    async def revoke_google(self) -> dict[str, Any]:
        result = await self.oauth.revoke(GOOGLE_CALENDAR_INTEGRATION_ID)
        await self.db.execute(
            """UPDATE integrations SET enabled=0,state='authorization_required',
            last_error=NULL,updated_at=? WHERE id=?""",
            (utcnow(), GOOGLE_CALENDAR_INTEGRATION_ID),
        )
        await self._update_google_tool_availability()
        return result

    async def set_google_enabled(self, enabled: bool) -> dict[str, Any]:
        oauth = await self.oauth.status(GOOGLE_CALENDAR_INTEGRATION_ID)
        if enabled and not oauth.get("authorized"):
            raise PermissionError("Authorize Google Calendar before enabling it")
        await self.db.execute(
            "UPDATE integrations SET enabled=?,state=?,last_error=NULL,updated_at=? WHERE id=?",
            (
                int(enabled),
                "connected" if enabled else "disabled",
                utcnow(),
                GOOGLE_CALENDAR_INTEGRATION_ID,
            ),
        )
        await self._update_google_tool_availability()
        return (await self.get_integration(GOOGLE_CALENDAR_INTEGRATION_ID)) or {}

    async def test_google(self) -> dict[str, Any]:
        try:
            result = await self.google.test_connection()
            await self.db.execute(
                """UPDATE integrations SET state='connected',last_error=NULL,
                last_connected_at=?,updated_at=? WHERE id=?""",
                (utcnow(), utcnow(), GOOGLE_CALENDAR_INTEGRATION_ID),
            )
            return result
        except Exception as exc:
            await self.db.execute(
                "UPDATE integrations SET state='unavailable',last_error=?,updated_at=? WHERE id=?",
                (str(exc), utcnow(), GOOGLE_CALENDAR_INTEGRATION_ID),
            )
            raise

    async def _update_google_tool_availability(self) -> None:
        integration = await self.get_integration(GOOGLE_CALENDAR_INTEGRATION_ID)
        if not integration:
            return
        available = bool(integration["enabled"] and integration.get("oauth", {}).get("authorized"))
        for definition in GOOGLE_TOOL_DEFINITIONS:
            permitted = (
                integration["permissions"].get("read", False)
                if definition["operation_type"] == "read"
                else integration["permissions"].get("write", False)
            )
            await self.db.execute(
                """UPDATE integration_tools SET enabled=?,available=?,updated_at=?
                WHERE id=?""",
                (
                    int(permitted),
                    int(available and permitted),
                    utcnow(),
                    definition["id"],
                ),
            )

    async def tools(self) -> list[dict[str, Any]]:
        rows = await self.db.fetch_all(
            """SELECT t.*,i.name AS integration_name,i.provider,i.state AS integration_state
            FROM integration_tools t JOIN integrations i ON i.id=t.integration_id
            ORDER BY i.name,t.display_name"""
        )
        result: list[dict[str, Any]] = []
        agents = await self.agent_engine.list_agents() if self.agent_engine else []
        for row in rows:
            item = dict(row)
            for field in ("input_schema_json", "output_schema_json", "metadata_json"):
                item[field.removesuffix("_json")] = json.loads(item.pop(field) or "{}")
            item["enabled"] = bool(item["enabled"])
            item["available"] = bool(item["available"])
            item["assigned_agents"] = [
                agent["id"] for agent in agents if item["id"] in agent.get("tools", [])
            ]
            result.append(item)
        return result

    async def set_tool_enabled(self, tool_id: str, enabled: bool) -> dict[str, Any]:
        row = await self.db.fetch_one(
            "SELECT integration_id FROM integration_tools WHERE id=?", (tool_id,)
        )
        if not row:
            raise KeyError("Integration tool not found")
        if str(row["integration_id"]).startswith("mcp-"):
            return await self.mcp.set_tool_enabled(tool_id, enabled)
        await self.db.execute(
            "UPDATE integration_tools SET enabled=?,updated_at=? WHERE id=?",
            (int(enabled), utcnow(), tool_id),
        )
        return next(item for item in await self.tools() if item["id"] == tool_id)

    async def assign_tool(self, tool_id: str, agent_id: str, assigned: bool) -> dict[str, Any]:
        if not self.agent_engine:
            raise RuntimeError("Agent Engine is unavailable")
        agent = await self.agent_engine.get_agent(agent_id)
        if not agent:
            raise KeyError("Agent not found")
        if not await self.db.fetch_one("SELECT id FROM integration_tools WHERE id=?", (tool_id,)):
            raise KeyError("Integration tool not found")
        tools = list(agent.get("tools") or [])
        if assigned and tool_id not in tools:
            tools.append(tool_id)
        if not assigned:
            tools = [value for value in tools if value != tool_id]
        await self.agent_engine.save_agent({"tools": tools}, agent_id)
        return next(item for item in await self.tools() if item["id"] == tool_id)

    async def sync_external_tools(self, integration_id: str | None = None) -> None:
        if not self.tool_registry:
            return
        if integration_id:
            self.tool_registry.remove_external_source(integration_id)
        else:
            self.tool_registry.remove_external_source(None)
        for item in await self.mcp.tools(integration_id):
            if not item["enabled"] or not item["available"]:
                continue

            async def handler(
                arguments: dict[str, Any],
                _context: Any,
                source_id: str = item["integration_id"],
                remote_name: str = item["remote_name"],
            ) -> dict[str, Any]:
                return await self.execute_mcp_tool(source_id, remote_name, arguments)

            self.tool_registry.register_external_tool(item, handler)

    async def execute_mcp_tool(
        self, integration_id: str, remote_name: str, arguments: dict[str, Any]
    ) -> dict[str, Any]:
        return await self._operation(
            integration_id,
            f"mcp:{remote_name}",
            arguments,
            lambda: self.mcp.call_tool(integration_id, remote_name, arguments),
        )

    def _zone(self, integration: dict[str, Any]) -> ZoneInfo:
        name = str(integration["config"].get("timezone") or "")
        if not name:
            raise ValueError("Calendar timezone is not configured")
        return ZoneInfo(name)

    def _calendar_range(
        self,
        arguments: dict[str, Any],
        integration: dict[str, Any],
        reference: datetime | None,
    ) -> tuple[datetime, datetime]:
        zone = self._zone(integration)
        now = (reference or datetime.now().astimezone()).astimezone(zone)
        if arguments.get("time_min") and arguments.get("time_max"):
            start = self._datetime(arguments["time_min"], zone)
            end = self._datetime(arguments["time_max"], zone)
            if end <= start:
                raise ValueError("Calendar range end must be after its start")
            return start, end
        expression = str(arguments.get("range_expression") or "").strip()
        normalized = expression.casefold().replace("ё", "е")
        if not normalized:
            raise ValueError("Specify the calendar period without asking the model to guess it")
        if "следующ" in normalized and "недел" in normalized:
            monday = now.date() + timedelta(days=(7 - now.weekday()))
            return (
                datetime.combine(monday, datetime_time.min, zone),
                datetime.combine(monday + timedelta(days=7), datetime_time.min, zone),
            )
        if ("эт" in normalized or "текущ" in normalized) and "недел" in normalized:
            monday = now.date() - timedelta(days=now.weekday())
            return (
                datetime.combine(monday, datetime_time.min, zone),
                datetime.combine(monday + timedelta(days=7), datetime_time.min, zone),
            )
        resolved = self.date_resolver.resolve(expression, reference=now)
        day = resolved.due_at.date() if resolved.due_at else resolved.due_date
        if day is None:
            raise ValueError("Could not resolve the calendar period")
        return (
            datetime.combine(day, datetime_time.min, zone),
            datetime.combine(day + timedelta(days=1), datetime_time.min, zone),
        )

    @staticmethod
    def _datetime(value: Any, zone: ZoneInfo) -> datetime:
        if isinstance(value, datetime):
            parsed = value
        else:
            parsed = datetime.fromisoformat(str(value).replace("Z", "+00:00"))
        if parsed.tzinfo is None:
            parsed = parsed.replace(tzinfo=zone)
        return parsed

    def _event_boundary(
        self,
        value: Any,
        expression: str | None,
        *,
        all_day: bool,
        zone: ZoneInfo,
        reference: datetime | None,
    ) -> date | datetime | None:
        if value is not None:
            if all_day:
                return value if isinstance(value, date) and not isinstance(value, datetime) else date.fromisoformat(str(value)[:10])
            return self._datetime(value, zone)
        if expression:
            resolved = self.date_resolver.resolve(expression, reference=reference)
            return resolved.due_date if all_day else resolved.due_at
        return None

    def _event_payload(
        self,
        arguments: dict[str, Any],
        integration: dict[str, Any],
        reference: datetime | None,
        *,
        partial: bool = False,
    ) -> dict[str, Any]:
        zone = self._zone(integration)
        all_day = bool(arguments.get("all_day", False))
        payload: dict[str, Any] = {}
        mapping = {
            "summary": "summary",
            "description": "description",
            "location": "location",
            "recurrence": "recurrence",
            "reminders": "reminders",
            "attendees": "attendees",
        }
        for source, target in mapping.items():
            if source in arguments and arguments[source] is not None:
                payload[target] = arguments[source]
        has_boundary = any(
            key in arguments
            for key in ("start", "end", "start_expression", "end_expression", "duration_minutes", "duration_days")
        )
        if partial and not has_boundary:
            return payload
        start = self._event_boundary(
            arguments.get("start"),
            arguments.get("start_expression"),
            all_day=all_day,
            zone=zone,
            reference=reference,
        )
        end = self._event_boundary(
            arguments.get("end"),
            arguments.get("end_expression"),
            all_day=all_day,
            zone=zone,
            reference=reference,
        )
        if start is None:
            raise ValueError("Event start is required and must be unambiguous")
        if end is None:
            if all_day and arguments.get("duration_days"):
                end = start + timedelta(days=int(arguments["duration_days"]))
            else:
                duration = arguments.get("duration_minutes") or integration["config"].get(
                    "default_event_duration_minutes"
                )
                if duration and isinstance(start, datetime):
                    end = start + timedelta(minutes=int(duration))
        if end is None:
            raise ValueError(
                "Event duration is unknown; provide an end, a duration, or configure a default"
            )
        if end <= start:
            raise ValueError("Event end must be after its start")
        if all_day:
            payload["start"] = {"date": start.isoformat()}
            payload["end"] = {"date": end.isoformat()}
        else:
            assert isinstance(start, datetime) and isinstance(end, datetime)
            payload["start"] = {"dateTime": start.isoformat(), "timeZone": str(zone)}
            payload["end"] = {"dateTime": end.isoformat(), "timeZone": str(zone)}
        return payload

    async def execute_google_tool(
        self,
        remote_name: str,
        arguments: dict[str, Any],
        *,
        reference: datetime | None = None,
    ) -> dict[str, Any]:
        tool_state = await self.db.fetch_one(
            """SELECT enabled,available FROM integration_tools
            WHERE integration_id=? AND remote_name=?""",
            (GOOGLE_CALENDAR_INTEGRATION_ID, remote_name),
        )
        if not tool_state or not tool_state["enabled"] or not tool_state["available"]:
            return {"ok": False, "error": "Google Calendar tool is disabled or unavailable"}
        integration = await self.get_integration(GOOGLE_CALENDAR_INTEGRATION_ID)
        if not integration:
            raise RuntimeError("Google Calendar integration is unavailable")
        calendar_id = str(arguments.get("calendar_id") or "primary")
        idempotency_key = str(arguments.get("idempotency_key") or "") or None

        async def run() -> dict[str, Any]:
            if remote_name == "list_calendars":
                return {"calendars": await self.google.list_calendars()}
            if remote_name in {"list_calendar_events", "search_calendar_events"}:
                if remote_name == "search_calendar_events" and not any(
                    arguments.get(key)
                    for key in ("time_min", "time_max", "range_expression")
                ):
                    zone = self._zone(integration)
                    center = (reference or datetime.now().astimezone()).astimezone(zone)
                    start, end = center - timedelta(days=365), center + timedelta(days=730)
                else:
                    start, end = self._calendar_range(arguments, integration, reference)
                if remote_name == "search_calendar_events":
                    return await self.google.search_events(
                        str(arguments.get("query") or ""),
                        calendar_id=calendar_id,
                        time_min=start,
                        time_max=end,
                        max_results=int(arguments.get("limit") or 50),
                    )
                return await self.google.list_events(
                    calendar_id,
                    time_min=start,
                    time_max=end,
                    max_results=int(arguments.get("limit") or 250),
                )
            if remote_name == "get_calendar_event":
                event = await self.google.get_event(calendar_id, str(arguments["event_id"]))
                return {"event": event}
            if remote_name == "create_calendar_event":
                key = idempotency_key or str(uuid.uuid4())
                event = self._event_payload(arguments, integration, reference)
                created = await self.google.create_event(
                    calendar_id,
                    event,
                    idempotency_key=key,
                    send_updates=str(arguments.get("send_updates") or "none"),
                )
                return {"event": created, "idempotency_key": key}
            if remote_name == "update_calendar_event":
                changes = self._event_payload(
                    arguments, integration, reference, partial=True
                )
                target_event_id = str(arguments["event_id"])
                if arguments.get("recurrence_scope") == "series":
                    current = await self.google.get_event(calendar_id, target_event_id)
                    if current and current.get("recurringEventId"):
                        target_event_id = str(current["recurringEventId"])
                updated = await self.google.update_event(
                    calendar_id,
                    target_event_id,
                    changes,
                    etag=arguments.get("etag"),
                    send_updates=str(arguments.get("send_updates") or "none"),
                )
                return {"event": updated}
            if remote_name == "delete_calendar_event":
                target_event_id = str(arguments["event_id"])
                if arguments.get("recurrence_scope") == "series":
                    current = await self.google.get_event(calendar_id, target_event_id)
                    if current and current.get("recurringEventId"):
                        target_event_id = str(current["recurringEventId"])
                return await self.google.delete_event(
                    calendar_id,
                    target_event_id,
                    etag=arguments.get("etag"),
                    send_updates=str(arguments.get("send_updates") or "none"),
                )
            if remote_name in {"get_free_busy", "find_available_slots"}:
                start, end = self._calendar_range(arguments, integration, reference)
                calendar_ids = [str(value) for value in arguments.get("calendar_ids") or [calendar_id]]
                if remote_name == "get_free_busy":
                    return await self.google.get_free_busy(
                        calendar_ids,
                        start,
                        end,
                        timezone=integration["config"].get("timezone"),
                    )
                workday_start = arguments.get("workday_start") or integration["config"].get(
                    "workday_start"
                )
                workday_end = arguments.get("workday_end") or integration["config"].get(
                    "workday_end"
                )
                if not workday_start or not workday_end:
                    raise ValueError(
                        "Working hours are not configured; specify them before finding slots"
                    )
                slots = await self.google.find_available_slots(
                    calendar_ids,
                    start,
                    end,
                    int(arguments["duration_minutes"]),
                    timezone=str(integration["config"]["timezone"]),
                    workday_start=str(workday_start),
                    workday_end=str(workday_end),
                    limit=int(arguments.get("limit") or 20),
                )
                return {"slots": slots}
            raise KeyError(f"Unknown Google Calendar tool: {remote_name}")

        return await self._operation(
            GOOGLE_CALENDAR_INTEGRATION_ID,
            remote_name,
            arguments,
            run,
            idempotency_key=idempotency_key,
        )

    async def _operation(
        self,
        integration_id: str,
        action: str,
        arguments: dict[str, Any],
        operation: Any,
        *,
        idempotency_key: str | None = None,
    ) -> dict[str, Any]:
        if idempotency_key:
            previous = await self.db.fetch_one(
                """SELECT result_json FROM integration_operations
                WHERE integration_id=? AND idempotency_key=? AND status='completed'""",
                (integration_id, idempotency_key),
            )
            if previous:
                result = json.loads(previous["result_json"])
                result["replayed"] = True
                return result
        operation_id = str(uuid.uuid4())
        started = time.perf_counter()
        started_at = utcnow()
        await self.db.execute(
            """INSERT INTO integration_operations(
                id,integration_id,action,status,idempotency_key,request_json,started_at
            ) VALUES(?,?,?,?,?,?,?)""",
            (
                operation_id,
                integration_id,
                action,
                "running",
                idempotency_key,
                _json(_redact(arguments)),
                started_at,
            ),
        )
        try:
            raw = operation()
            result = await raw if hasattr(raw, "__await__") else raw
            wrapped = {"ok": True, **result}
            status, error = "completed", None
        except asyncio.CancelledError:
            wrapped = {"ok": False, "error": "Operation cancelled"}
            status, error = "cancelled", "Operation cancelled"
            raise
        except Exception as exc:
            wrapped = {"ok": False, "error": str(exc)}
            status, error = "failed", str(exc)
        duration_ms = int((time.perf_counter() - started) * 1000)
        await self.db.execute(
            """UPDATE integration_operations SET status=?,duration_ms=?,result_json=?,
            error=?,finished_at=? WHERE id=?""",
            (
                status,
                duration_ms,
                _json(_redact(wrapped)),
                error,
                utcnow(),
                operation_id,
            ),
        )
        await self._update_metrics(integration_id, status == "completed", duration_ms, error)
        return wrapped

    async def _update_metrics(
        self, integration_id: str, success: bool, duration_ms: int, error: str | None
    ) -> None:
        row = await self.db.fetch_one(
            "SELECT metrics_json FROM integrations WHERE id=?", (integration_id,)
        )
        metrics = json.loads((row or {}).get("metrics_json") or "{}")
        metrics["requests"] = int(metrics.get("requests", 0)) + 1
        key = "successes" if success else "failures"
        metrics[key] = int(metrics.get(key, 0)) + 1
        metrics["duration_ms"] = int(metrics.get("duration_ms", 0)) + duration_ms
        metrics["last_duration_ms"] = duration_ms
        await self.db.execute(
            "UPDATE integrations SET metrics_json=?,last_error=?,updated_at=? WHERE id=?",
            (_json(metrics), error, utcnow(), integration_id),
        )

    async def operation_history(self, limit: int = 200) -> list[dict[str, Any]]:
        rows = await self.db.fetch_all(
            """SELECT o.*,i.name AS integration_name FROM integration_operations o
            JOIN integrations i ON i.id=o.integration_id
            ORDER BY o.started_at DESC LIMIT ?""",
            (limit,),
        )
        for row in rows:
            row["request"] = json.loads(row.pop("request_json") or "{}")
            row["result"] = json.loads(row.pop("result_json") or "{}")
        return rows

    async def sync_google(self, calendar_ids: list[str] | None = None) -> list[dict[str, Any]]:
        integration = await self.get_integration(GOOGLE_CALENDAR_INTEGRATION_ID)
        if not integration or not integration["enabled"]:
            raise PermissionError("Google Calendar integration is disabled")
        targets = calendar_ids or integration["config"].get("calendar_ids") or ["primary"]
        results: list[dict[str, Any]] = []
        for calendar_id in targets:
            try:
                results.append(await self.google.sync_calendar(str(calendar_id)))
            except Exception as exc:
                results.append({"ok": False, "calendar_id": calendar_id, "error": str(exc)})
        return results

    async def _sync_loop(self) -> None:
        next_mcp_refresh = datetime.now(UTC) + timedelta(minutes=5)
        while not self._stop.is_set():
            try:
                integration = await self.get_integration(GOOGLE_CALENDAR_INTEGRATION_ID)
                if integration and integration["enabled"]:
                    status = await self.google.sync_status()
                    latest = max(
                        (
                            datetime.fromisoformat(item["updated_at"])
                            for item in status
                            if item.get("updated_at")
                        ),
                        default=None,
                    )
                    interval = timedelta(
                        minutes=int(integration["config"].get("sync_interval_minutes") or 15)
                    )
                    if latest is None or datetime.now(UTC) - latest.astimezone(UTC) >= interval:
                        await self.sync_google()
                if datetime.now(UTC) >= next_mcp_refresh:
                    await self.mcp.refresh_connected()
                    next_mcp_refresh = datetime.now(UTC) + timedelta(minutes=5)
            except asyncio.CancelledError:
                raise
            except Exception:
                pass
            try:
                await asyncio.wait_for(self._stop.wait(), timeout=60)
            except TimeoutError:
                continue
