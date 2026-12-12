from __future__ import annotations

import asyncio
import base64
import hashlib
import json
import time
from datetime import UTC, datetime, timedelta
from datetime import time as datetime_time
from typing import Any
from urllib.parse import quote
from zoneinfo import ZoneInfo, ZoneInfoNotFoundError

import httpx

from .db import Database
from .oauth import OAuthManager

GOOGLE_CALENDAR_INTEGRATION_ID = "google-calendar"
GOOGLE_CALENDAR_API = "https://www.googleapis.com/calendar/v3"


def utcnow() -> datetime:
    return datetime.now(UTC)


def iso_now() -> str:
    return utcnow().isoformat()


def _json(value: Any) -> str:
    return json.dumps(value, ensure_ascii=False, default=str)


class GoogleCalendarProvider:
    """Deterministic Google Calendar REST adapter with stale-aware local caching."""

    def __init__(
        self,
        db: Database,
        oauth: OAuthManager,
        *,
        integration_id: str = GOOGLE_CALENDAR_INTEGRATION_ID,
        api_base_url: str = GOOGLE_CALENDAR_API,
        http_client_factory: Any | None = None,
    ) -> None:
        self.db = db
        self.oauth = oauth
        self.integration_id = integration_id
        self.api_base_url = api_base_url.rstrip("/")
        self.http_client_factory = http_client_factory or httpx.AsyncClient

    async def _integration(self) -> dict[str, Any]:
        row = await self.db.fetch_one(
            "SELECT * FROM integrations WHERE id=?", (self.integration_id,)
        )
        if not row:
            raise RuntimeError("Google Calendar integration is not configured")
        result = dict(row)
        for field in (
            "config_json",
            "permissions_json",
            "timeouts_json",
            "retry_policy_json",
            "metrics_json",
        ):
            result[field.removesuffix("_json")] = json.loads(result.pop(field) or "{}")
        return result

    async def _require(self, permission: str) -> dict[str, Any]:
        integration = await self._integration()
        if not integration["enabled"]:
            raise PermissionError("Google Calendar integration is disabled")
        if not integration["permissions"].get(permission, False):
            raise PermissionError(f"Google Calendar {permission} permission is disabled")
        return integration

    async def _request(
        self,
        method: str,
        path: str,
        *,
        params: dict[str, Any] | None = None,
        json_body: dict[str, Any] | None = None,
        headers: dict[str, str] | None = None,
        allow_not_found: bool = False,
    ) -> httpx.Response:
        integration = await self._integration()
        timeouts = integration.get("timeouts") or {}
        retry = integration.get("retry_policy") or {}
        timeout = float(timeouts.get("request_seconds", 30))
        max_attempts = max(1, min(5, int(retry.get("max_attempts", 3))))
        base_delay = max(0.1, min(10.0, float(retry.get("base_delay_seconds", 0.5))))
        refreshed = False
        last_error: Exception | None = None
        for attempt in range(max_attempts):
            token = await self.oauth.get_access_token(self.integration_id)
            request_headers = {
                "Authorization": f"Bearer {token}",
                "Accept": "application/json",
            }
            request_headers.update(headers or {})
            try:
                async with self.http_client_factory(
                    timeout=timeout, follow_redirects=False
                ) as client:
                    response = await client.request(
                        method,
                        f"{self.api_base_url}{path}",
                        params=params,
                        json=json_body,
                        headers=request_headers,
                    )
                if response.status_code == 401 and not refreshed:
                    await self.oauth.refresh(self.integration_id)
                    refreshed = True
                    continue
                if allow_not_found and response.status_code == 404:
                    return response
                if response.status_code not in {429, 500, 502, 503, 504}:
                    response.raise_for_status()
                    return response
                last_error = httpx.HTTPStatusError(
                    f"Google Calendar returned HTTP {response.status_code}",
                    request=response.request,
                    response=response,
                )
                retry_after = response.headers.get("Retry-After")
                delay = min(30.0, float(retry_after)) if retry_after and retry_after.isdigit() else min(
                    30.0, base_delay * (2**attempt)
                )
            except (httpx.TimeoutException, httpx.NetworkError) as exc:
                last_error = exc
                delay = min(30.0, base_delay * (2**attempt))
            if attempt + 1 < max_attempts:
                await asyncio.sleep(delay)
        if last_error:
            raise last_error
        raise RuntimeError("Google Calendar request failed")

    async def test_connection(self) -> dict[str, Any]:
        await self._require("read")
        started = time.perf_counter()
        response = await self._request(
            "GET", "/users/me/calendarList", params={"maxResults": 1}
        )
        return {
            "ok": True,
            "http_status": response.status_code,
            "duration_ms": int((time.perf_counter() - started) * 1000),
        }

    async def list_calendars(self) -> list[dict[str, Any]]:
        await self._require("read")
        items: list[dict[str, Any]] = []
        page_token: str | None = None
        while True:
            params: dict[str, Any] = {"maxResults": 250, "showHidden": True}
            if page_token:
                params["pageToken"] = page_token
            data = (await self._request("GET", "/users/me/calendarList", params=params)).json()
            items.extend(data.get("items") or [])
            page_token = data.get("nextPageToken")
            if not page_token:
                break
        return items

    async def list_events(
        self,
        calendar_id: str,
        *,
        time_min: datetime,
        time_max: datetime,
        query: str | None = None,
        max_results: int = 250,
        allow_cached: bool = True,
    ) -> dict[str, Any]:
        await self._require("read")
        if time_min.tzinfo is None or time_max.tzinfo is None:
            raise ValueError("Calendar range must include a timezone")
        if time_max <= time_min:
            raise ValueError("Calendar range end must be after its start")
        params: dict[str, Any] = {
            "timeMin": time_min.isoformat(),
            "timeMax": time_max.isoformat(),
            "singleEvents": "true",
            "orderBy": "startTime",
            "showDeleted": "false",
            "maxResults": min(2500, max(1, max_results)),
        }
        if query:
            params["q"] = query
        events: list[dict[str, Any]] = []
        page_token: str | None = None
        try:
            while True:
                if page_token:
                    params["pageToken"] = page_token
                data = (
                    await self._request(
                        "GET",
                        f"/calendars/{quote(calendar_id, safe='')}/events",
                        params=params,
                    )
                ).json()
                events.extend(data.get("items") or [])
                page_token = data.get("nextPageToken")
                if not page_token:
                    break
            await self._cache_events(calendar_id, events)
            return {"events": events, "fresh": True, "source": "google"}
        except Exception as exc:
            if not allow_cached:
                raise
            cached = await self.cached_events(calendar_id, time_min, time_max, query=query)
            if not cached:
                raise
            return {
                "events": cached,
                "fresh": False,
                "source": "cache",
                "warning": "Google Calendar is unavailable; cached data may be stale",
                "error": str(exc),
            }

    async def search_events(
        self,
        query: str,
        *,
        calendar_id: str = "primary",
        time_min: datetime,
        time_max: datetime,
        max_results: int = 50,
    ) -> dict[str, Any]:
        if not query.strip():
            raise ValueError("Event search query is required")
        return await self.list_events(
            calendar_id,
            time_min=time_min,
            time_max=time_max,
            query=query.strip(),
            max_results=max_results,
        )

    async def get_event(
        self, calendar_id: str, event_id: str, *, allow_missing: bool = False
    ) -> dict[str, Any] | None:
        await self._require("read")
        response = await self._request(
            "GET",
            f"/calendars/{quote(calendar_id, safe='')}/events/{quote(event_id, safe='')}",
            allow_not_found=allow_missing,
        )
        if response.status_code == 404:
            return None
        event = response.json()
        await self._cache_events(calendar_id, [event])
        return event

    @staticmethod
    def event_id_for_key(idempotency_key: str) -> str:
        digest = hashlib.sha256(idempotency_key.encode("utf-8")).digest()[:20]
        return "sm" + base64.b32hexencode(digest).decode("ascii").rstrip("=").lower()

    async def create_event(
        self,
        calendar_id: str,
        event: dict[str, Any],
        *,
        idempotency_key: str,
        send_updates: str = "none",
    ) -> dict[str, Any]:
        await self._require("write")
        event_id = self.event_id_for_key(idempotency_key)
        body = dict(event)
        body["id"] = event_id
        params = {"sendUpdates": send_updates}
        try:
            response = await self._request(
                "POST",
                f"/calendars/{quote(calendar_id, safe='')}/events",
                params=params,
                json_body=body,
            )
            created = response.json()
        except httpx.HTTPStatusError as exc:
            if exc.response.status_code != 409:
                # The request may have reached Google before a network/5xx failure.
                existing = await self.get_event(calendar_id, event_id, allow_missing=True)
                if existing is None:
                    raise
                created = existing
            else:
                existing = await self.get_event(calendar_id, event_id, allow_missing=True)
                if existing is None:
                    raise
                created = existing
        except (httpx.TimeoutException, httpx.NetworkError):
            existing = await self.get_event(calendar_id, event_id, allow_missing=True)
            if existing is None:
                raise
            created = existing
        await self._cache_events(calendar_id, [created])
        return created

    async def update_event(
        self,
        calendar_id: str,
        event_id: str,
        changes: dict[str, Any],
        *,
        etag: str | None = None,
        send_updates: str = "none",
    ) -> dict[str, Any]:
        await self._require("write")
        if not changes:
            current = await self.get_event(calendar_id, event_id)
            if current is None:
                raise KeyError("Calendar event not found")
            return current
        if etag is None:
            current = await self.get_event(calendar_id, event_id)
            if current is None:
                raise KeyError("Calendar event not found")
            etag = current.get("etag")
        headers = {"If-Match": etag} if etag else None
        try:
            response = await self._request(
                "PATCH",
                f"/calendars/{quote(calendar_id, safe='')}/events/{quote(event_id, safe='')}",
                params={"sendUpdates": send_updates},
                json_body=changes,
                headers=headers,
            )
        except httpx.HTTPStatusError as exc:
            if exc.response.status_code == 412:
                raise RuntimeError(
                    "Calendar event changed in Google Calendar; refresh it before retrying"
                ) from exc
            raise
        updated = response.json()
        await self._cache_events(calendar_id, [updated])
        return updated

    async def delete_event(
        self,
        calendar_id: str,
        event_id: str,
        *,
        etag: str | None = None,
        send_updates: str = "none",
    ) -> dict[str, Any]:
        await self._require("write")
        if etag is None:
            current = await self.get_event(calendar_id, event_id, allow_missing=True)
            if current is None:
                return {"id": event_id, "deleted": True, "already_missing": True}
            etag = current.get("etag")
        response = await self._request(
            "DELETE",
            f"/calendars/{quote(calendar_id, safe='')}/events/{quote(event_id, safe='')}",
            params={"sendUpdates": send_updates},
            headers={"If-Match": etag} if etag else None,
            allow_not_found=True,
        )
        await self.db.execute(
            """UPDATE calendar_event_cache SET deleted=1,status='cancelled',synced_at=?
            WHERE integration_id=? AND calendar_id=? AND event_id=?""",
            (iso_now(), self.integration_id, calendar_id, event_id),
        )
        return {
            "id": event_id,
            "deleted": True,
            "already_missing": response.status_code == 404,
        }

    async def get_free_busy(
        self,
        calendar_ids: list[str],
        time_min: datetime,
        time_max: datetime,
        *,
        timezone: str | None = None,
    ) -> dict[str, Any]:
        await self._require("read")
        if not calendar_ids:
            raise ValueError("At least one calendar is required")
        if time_min.tzinfo is None or time_max.tzinfo is None or time_max <= time_min:
            raise ValueError("A valid timezone-aware free/busy range is required")
        body: dict[str, Any] = {
            "timeMin": time_min.isoformat(),
            "timeMax": time_max.isoformat(),
            "items": [{"id": value} for value in calendar_ids],
        }
        if timezone:
            body["timeZone"] = timezone
        return (await self._request("POST", "/freeBusy", json_body=body)).json()

    async def find_available_slots(
        self,
        calendar_ids: list[str],
        time_min: datetime,
        time_max: datetime,
        duration_minutes: int,
        *,
        timezone: str,
        workday_start: str,
        workday_end: str,
        limit: int = 20,
    ) -> list[dict[str, str]]:
        if duration_minutes <= 0:
            raise ValueError("Slot duration must be positive")
        try:
            zone = ZoneInfo(timezone)
        except ZoneInfoNotFoundError as exc:
            raise ValueError(f"Unknown timezone: {timezone}") from exc
        try:
            start_clock = datetime_time.fromisoformat(workday_start)
            end_clock = datetime_time.fromisoformat(workday_end)
        except ValueError as exc:
            raise ValueError("Working hours must use HH:MM format") from exc
        if end_clock <= start_clock:
            raise ValueError("Working day end must be after its start")
        data = await self.get_free_busy(
            calendar_ids, time_min, time_max, timezone=timezone
        )
        busy: list[tuple[datetime, datetime]] = []
        for calendar in (data.get("calendars") or {}).values():
            for block in calendar.get("busy") or []:
                busy.append(
                    (
                        datetime.fromisoformat(block["start"].replace("Z", "+00:00")),
                        datetime.fromisoformat(block["end"].replace("Z", "+00:00")),
                    )
                )
        busy.sort(key=lambda value: value[0])
        duration = timedelta(minutes=duration_minutes)
        cursor_date = time_min.astimezone(zone).date()
        final_date = time_max.astimezone(zone).date()
        slots: list[dict[str, str]] = []
        while cursor_date <= final_date and len(slots) < limit:
            day_start = datetime.combine(cursor_date, start_clock, zone)
            day_end = datetime.combine(cursor_date, end_clock, zone)
            cursor = max(day_start, time_min.astimezone(zone))
            boundary = min(day_end, time_max.astimezone(zone))
            for busy_start, busy_end in busy:
                local_start = busy_start.astimezone(zone)
                local_end = busy_end.astimezone(zone)
                if local_end <= cursor or local_start >= boundary:
                    continue
                if cursor + duration <= local_start:
                    slots.append(
                        {"start": cursor.isoformat(), "end": (cursor + duration).isoformat()}
                    )
                    if len(slots) >= limit:
                        break
                cursor = max(cursor, local_end)
            if len(slots) < limit and cursor + duration <= boundary:
                slots.append(
                    {"start": cursor.isoformat(), "end": (cursor + duration).isoformat()}
                )
            cursor_date += timedelta(days=1)
        return slots[:limit]

    async def sync_calendar(self, calendar_id: str) -> dict[str, Any]:
        await self._require("read")
        row = await self.db.fetch_one(
            "SELECT * FROM calendar_sync_state WHERE integration_id=? AND calendar_id=?",
            (self.integration_id, calendar_id),
        )
        sync_token = str(row["sync_token"]) if row and row.get("sync_token") else None
        full = sync_token is None
        params: dict[str, Any] = {
            "showDeleted": "true",
            "maxResults": 2500,
        }
        if sync_token:
            params["syncToken"] = sync_token
        else:
            params["timeMin"] = (utcnow() - timedelta(days=90)).isoformat()
        events: list[dict[str, Any]] = []
        next_sync_token: str | None = None
        try:
            while True:
                response = await self._request(
                    "GET",
                    f"/calendars/{quote(calendar_id, safe='')}/events",
                    params=params,
                )
                data = response.json()
                events.extend(data.get("items") or [])
                page_token = data.get("nextPageToken")
                if page_token:
                    params["pageToken"] = page_token
                    continue
                next_sync_token = data.get("nextSyncToken")
                break
        except httpx.HTTPStatusError as exc:
            if exc.response.status_code == 410 and sync_token:
                await self.db.execute(
                    "DELETE FROM calendar_sync_state WHERE integration_id=? AND calendar_id=?",
                    (self.integration_id, calendar_id),
                )
                return await self.sync_calendar(calendar_id)
            await self._record_sync_state(calendar_id, sync_token, "error", str(exc), full)
            raise
        await self._cache_events(calendar_id, events)
        await self._record_sync_state(
            calendar_id, next_sync_token, "idle", None, full
        )
        return {
            "ok": True,
            "calendar_id": calendar_id,
            "full": full,
            "events": len(events),
            "sync_token_received": bool(next_sync_token),
        }

    async def _record_sync_state(
        self,
        calendar_id: str,
        sync_token: str | None,
        status: str,
        error: str | None,
        full: bool,
    ) -> None:
        now = iso_now()
        await self.db.execute(
            """INSERT INTO calendar_sync_state(
                integration_id,calendar_id,sync_token,status,last_full_sync_at,
                last_incremental_sync_at,last_error,updated_at
            ) VALUES(?,?,?,?,?,?,?,?)
            ON CONFLICT(integration_id,calendar_id) DO UPDATE SET
                sync_token=excluded.sync_token,status=excluded.status,
                last_full_sync_at=CASE WHEN ? THEN excluded.updated_at
                    ELSE calendar_sync_state.last_full_sync_at END,
                last_incremental_sync_at=CASE WHEN ? THEN calendar_sync_state.last_incremental_sync_at
                    ELSE excluded.updated_at END,
                last_error=excluded.last_error,updated_at=excluded.updated_at""",
            (
                self.integration_id,
                calendar_id,
                sync_token,
                status,
                now if full else None,
                None if full else now,
                error,
                now,
                int(full),
                int(full),
            ),
        )

    async def _cache_events(
        self, calendar_id: str, events: list[dict[str, Any]]
    ) -> None:
        if not events:
            return
        now = utcnow()
        integration = await self._integration()
        freshness_minutes = max(
            1, int((integration.get("config") or {}).get("cache_freshness_minutes", 15))
        )
        stale_after = (now + timedelta(minutes=freshness_minutes)).isoformat()

        def operation(connection: Any) -> None:
            for event in events:
                event_id = str(event.get("id") or "")
                if not event_id:
                    continue
                start = event.get("start") or {}
                end = event.get("end") or {}
                start_at = start.get("dateTime") or start.get("date")
                end_at = end.get("dateTime") or end.get("date")
                deleted = event.get("status") == "cancelled"
                connection.execute(
                    """INSERT INTO calendar_event_cache(
                        integration_id,calendar_id,event_id,etag,status,summary,start_at,end_at,
                        all_day,recurring_event_id,deleted,payload_json,synced_at,stale_after
                    ) VALUES(?,?,?,?,?,?,?,?,?,?,?,?,?,?)
                    ON CONFLICT(integration_id,calendar_id,event_id) DO UPDATE SET
                        etag=excluded.etag,status=excluded.status,summary=excluded.summary,
                        start_at=excluded.start_at,end_at=excluded.end_at,
                        all_day=excluded.all_day,recurring_event_id=excluded.recurring_event_id,
                        deleted=excluded.deleted,payload_json=excluded.payload_json,
                        synced_at=excluded.synced_at,stale_after=excluded.stale_after""",
                    (
                        self.integration_id,
                        calendar_id,
                        event_id,
                        event.get("etag"),
                        event.get("status") or "confirmed",
                        event.get("summary") or "",
                        start_at,
                        end_at,
                        int("date" in start and "dateTime" not in start),
                        event.get("recurringEventId"),
                        int(deleted),
                        _json(event),
                        now.isoformat(),
                        stale_after,
                    ),
                )

        await self.db.run(operation)

    async def cached_events(
        self,
        calendar_id: str,
        time_min: datetime,
        time_max: datetime,
        *,
        query: str | None = None,
    ) -> list[dict[str, Any]]:
        sql = """SELECT payload_json,stale_after FROM calendar_event_cache
            WHERE integration_id=? AND calendar_id=? AND deleted=0
            AND COALESCE(end_at,start_at)>=? AND COALESCE(start_at,end_at)<?"""
        parameters: list[Any] = [
            self.integration_id,
            calendar_id,
            time_min.date().isoformat(),
            time_max.isoformat(),
        ]
        if query:
            sql += " AND summary LIKE ? COLLATE NOCASE"
            parameters.append(f"%{query}%")
        sql += " ORDER BY start_at"
        rows = await self.db.fetch_all(sql, parameters)
        return [json.loads(row["payload_json"]) for row in rows]

    async def sync_status(self) -> list[dict[str, Any]]:
        return await self.db.fetch_all(
            """SELECT calendar_id,status,last_full_sync_at,last_incremental_sync_at,
            last_error,updated_at FROM calendar_sync_state
            WHERE integration_id=? ORDER BY calendar_id""",
            (self.integration_id,),
        )
