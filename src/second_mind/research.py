"""Bounded read-only providers. Resolve once, connect to the validated IP, retain TLS SNI."""

import asyncio
import ipaddress
import json
import re
import shutil
import socket
import xml.etree.ElementTree as ET
from datetime import UTC, datetime, timedelta
from email.utils import parsedate_to_datetime
from typing import Protocol

import aiohttp
import psutil
from yarl import URL

from .automation_rules import Automation, RuleError, lookup, number, zone
from .tools import ToolContext


class ResearchProvider(Protocol):
    async def read(self, c: Automation, now: datetime) -> tuple[dict, str]: ...


SENSITIVE = re.compile(
    r"(?i)(?:password|passwd|secret|api[_-]?key|token|authorization|cookie|bearer\s+|gh[pousr]_|sk-[a-zA-Z0-9]{10})"
)


def clean(value):
    text = str(value)
    if SENSITIVE.search(text):
        return "[скрыто]"
    return re.sub(r"(?is)<think>.*?(?:</think>|$)", "", text).strip()[:3000]


def endpoint(c):
    if c.source == "github":
        if not re.fullmatch(r"[\w.-]+/[\w.-]+", c.endpoint) or ".." in c.endpoint:
            raise RuleError("Укажите владельца и репозиторий в формате owner/repo")
        return URL(f"https://api.github.com/repos/{c.endpoint}/releases/latest")
    url = URL(c.endpoint)
    if (
        url.scheme not in ("http", "https")
        or not url.host
        or url.user is not None
        or url.fragment
        or "%" in url.host
        or SENSITIVE.search(str(url.human_repr()))
    ):
        raise RuleError("Нужен явный HTTP(S) адрес без паролей и токенов")
    return url


async def resolve(url, local):
    infos = await asyncio.get_running_loop().getaddrinfo(
        url.raw_host, url.port, type=socket.SOCK_STREAM
    )
    for info in infos:
        address = ipaddress.ip_address(info[4][0])
        ip = getattr(address, "ipv4_mapped", None) or address
        if (
            ip.is_multicast
            or ip.is_link_local
            or ip.is_unspecified
            or ip.is_reserved
            or (not local and not ip.is_global)
        ):
            raise RuleError("Адрес запрещён политикой сетевого доступа")
    return url.with_host(infos[0][4][0])


def extract(c, obj):
    expected = c.identity
    if not isinstance(obj, dict) or any(str(lookup(obj, k)) != v for k, v in expected.items()):
        raise RuleError("Источник вернул другой объект или единицу измерения")
    value = lookup(obj, c.field)
    if (
        not isinstance(value, (bool, int, float, str, list))
        or isinstance(value, list)
        and not all(isinstance(x, (str, float, int)) for x in value)
    ):
        raise RuleError("Выберите простое поле источника")
    if len(json.dumps(value)) > 8000 or SENSITIVE.search(str(value)):
        raise RuleError("Значение слишком велико или содержит секрет")
    if c.source == "price" and (not number(value) or value < 0):
        raise RuleError("Нет подтверждённой числовой цены")
    identity = dict(expected)
    if c.source == "price":
        for key in ("sku", "variant", "package", "currency", "shipping", "price_type"):
            if key in obj:
                identity[key] = str(obj[key])[:100]
    return {"value": value, "identity": identity, "unit": identity.get("currency", c.unit)}


def parse_feed(raw):
    text = raw.decode("utf-8-sig")
    if "<!DOCTYPE" in text.upper() or "<!ENTITY" in text.upper():
        raise RuleError("Неподдерживаемый формат ленты")
    root = ET.fromstring(text)
    entries = root.findall(".//{*}item") + root.findall("{*}entry")
    if root.tag.split("}")[-1] not in ("rss", "feed", "RDF"):
        raise RuleError("Нет ленты RSS или Atom")
    return [clean(x.findtext("{*}title") or x.findtext("{*}id") or "")[:160] for x in entries[:30]]


class Sources:
    def __init__(self, container):
        self.core = container
        self.db = container.db

    async def remote(self, c, now):
        url = endpoint(c)
        key = str(url)
        headers = {"Accept-Encoding": "identity", "User-Agent": "Second-Mind/0.7"}
        cache = None
        if c.source == "github":
            cache = await self.db.fetch_one("SELECT * FROM research_cache WHERE url=?", (key,))
            if cache:
                if cache["retry_at"] and now.isoformat() < cache["retry_at"]:
                    raise RuleError("GitHub временно ограничил запросы")
                if cache["value"] and now - datetime.fromisoformat(cache["checked_at"]) < timedelta(
                    minutes=5
                ):
                    return cache["value"]
                if cache["etag"]:
                    headers["If-None-Match"] = cache["etag"]
        target = await resolve(url, c.local_http)
        headers["Host"] = url.host_port_subcomponent
        async with (
            aiohttp.ClientSession(
                timeout=aiohttp.ClientTimeout(total=10), auto_decompress=False, trust_env=False
            ) as session,
            session.get(
                target,
                headers=headers,
                server_hostname=url.raw_host if url.scheme == "https" else None,
                allow_redirects=False,
            ) as response,
        ):
            if c.source == "http":
                return 200 <= response.status < 400
            if c.source == "github" and response.status in (403, 429, 503):
                delay = response.headers.get("Retry-After", "")
                until = now + timedelta(minutes=15)
                if delay.isdigit():
                    until = now + timedelta(seconds=min(int(delay), 86400))
                elif delay:
                    until = parsedate_to_datetime(delay)
                elif response.headers.get("X-RateLimit-Reset", "").isdigit():
                    until = datetime.fromtimestamp(int(response.headers["X-RateLimit-Reset"]), UTC)
                await self.db.execute(
                    """INSERT INTO research_cache(url,retry_at) VALUES(?,?)
                 ON CONFLICT(url) DO UPDATE SET retry_at=excluded.retry_at""",
                    (key, until.astimezone(UTC).isoformat()),
                )
                raise RuleError("GitHub временно ограничил запросы")
            if response.status == 304 and cache and cache["value"]:
                await self.db.execute(
                    "UPDATE research_cache SET checked_at=? WHERE url=?", (now.isoformat(), key)
                )
                return cache["value"]
            if response.status != 200:
                raise RuleError(f"Источник ответил HTTP {response.status}")
            raw = bytearray()
            async for chunk in response.content.iter_chunked(16384):
                raw.extend(chunk)
                if len(raw) > 1024 * 1024:
                    raise RuleError("Ответ превышает 1 МБ")
            if c.source == "rss":
                return parse_feed(raw)
            obj = json.loads(raw)
            if c.source != "github":
                return extract(c, obj)
            tag = lookup(obj, "tag_name")
            if not isinstance(tag, str) or not tag or len(tag) > 150:
                raise RuleError("Не удалось определить версию")
            await self.db.execute(
                "INSERT OR REPLACE INTO research_cache(url,etag,value,checked_at) VALUES(?,?,?,?)",
                (key, response.headers.get("ETag"), clean(tag), now.isoformat()),
            )
            return clean(tag)

    async def briefing(self, c, now, *, include_workspace=True):
        local = now.astimezone(zone(c.timezone))
        today = local.date()
        tomorrow = today + timedelta(days=1)
        end = today + timedelta(
            days=7 if c.source == "week" else 2 if c.source in ("tomorrow", "evening") else 1
        )
        start = tomorrow if c.source == "tomorrow" else today
        lines = [f"{c.name} · {start:%d.%m.%Y}"]
        count = 0
        if "tasks" in c.sections or c.source in ("tasks", "overdue", "deadlines", "suggestions"):
            tasks = await self.db.fetch_all(
                """SELECT id,title,status,priority,due_at,due_date,updated_at FROM tasks
             WHERE status IN ('open','in_progress') OR (status='completed' AND updated_at>=?)
             ORDER BY priority DESC,coalesce(due_at,due_date,'9999') LIMIT 500""",
                ((now - timedelta(days=2)).isoformat(),),
            )
            groups = {}
            for t in tasks:
                due = (
                    datetime.fromisoformat(t["due_at"]).astimezone(local.tzinfo)
                    if t["due_at"]
                    else None
                )
                day = (
                    due.date()
                    if due
                    else datetime.fromisoformat(t["due_date"]).date()
                    if t["due_date"]
                    else None
                )
                if t["status"] == "completed":
                    if (
                        c.source != "evening"
                        or datetime.fromisoformat(t["updated_at"]).astimezone(local.tzinfo).date()
                        != today
                    ):
                        continue
                    label = "Выполнено"
                elif day and (day < today or due and due < now):
                    if c.source in ("deadlines", "tomorrow") or (
                        c.source == "tasks" and "сегодня" in c.instruction.casefold()
                    ):
                        continue
                    label = "Просрочено"
                elif c.source in ("overdue", "suggestions"):
                    continue
                elif day and start <= day < end:
                    label = (
                        "Завтра"
                        if day == tomorrow
                        else "Сегодня"
                        if day == today
                        else day.strftime("%d.%m")
                    )
                elif c.source in ("deadlines", "tomorrow") or (
                    c.source == "tasks" and "сегодня" in c.instruction.casefold()
                ):
                    continue
                else:
                    label = "Открытые задачи"
                count += 1
                groups.setdefault(label, []).append(
                    ("★ " if t["priority"] else "")
                    + clean(t["title"])[:100]
                    + (f" · {due:%H:%M}" if due else "")
                )
            for label, items in groups.items():
                lines.append(f"{label} ({len(items)})\n• " + "\n• ".join(items[:5]))
            if not count:
                lines.append("Подходящих задач нет")
        if "calendar" in c.sections or c.source == "calendar":
            events = await self.db.fetch_all(
                """SELECT summary,start_at,stale_after,all_day FROM calendar_event_cache
              JOIN integrations ON integrations.id=integration_id WHERE enabled=1 AND deleted=0 AND status!='cancelled'
              AND start_at>=? AND start_at<? ORDER BY start_at LIMIT 100""",
                ((start - timedelta(days=1)).isoformat(), (end + timedelta(days=1)).isoformat()),
            )
            if c.source == "calendar" and not events:
                if not await self.db.fetch_one(
                    """SELECT 1 FROM calendar_sync_state WHERE
                    coalesce(last_incremental_sync_at,last_full_sync_at)>=? LIMIT 1""",
                    ((now - timedelta(hours=1)).isoformat(),),
                ):
                    raise RuleError("Нет свежей синхронизации календаря")
                lines.append("Событий в синхронизированном календаре нет")
            for e in events:
                dt = datetime.fromisoformat(e["start_at"])
                dt = dt.astimezone(local.tzinfo) if dt.tzinfo else dt.replace(tzinfo=local.tzinfo)
                if start <= dt.date() < end:
                    stale = " · нужна синхронизация" if e["stale_after"] < now.isoformat() else ""
                    lines.append(
                        f"{dt:%d.%m} "
                        + ("весь день" if e["all_day"] else dt.strftime("%H:%M"))
                        + " · "
                        + clean(e["summary"])[:100]
                        + stale
                    )
                    count += 1
        if "reminders" in c.sections:
            reminders = await self.db.fetch_all(
                "SELECT text,due_at FROM reminders WHERE status='scheduled' AND due_at>=? ORDER BY due_at LIMIT 25",
                (now.isoformat(),),
            )
            for r in reminders:
                dt = datetime.fromisoformat(r["due_at"]).astimezone(local.tzinfo)
                if start <= dt.date() < end:
                    lines.append(f"Напоминание · {dt:%d.%m %H:%M} · " + clean(r["text"])[:120])
                    count += 1
        if "results" in c.sections:
            for r in await self.db.fetch_all(
                """SELECT json_extract(config,'$.name') AS name,last_result FROM automations
              WHERE last_at>=? AND json_extract(config,'$.importance')>=2 AND json_extract(config,'$.source') NOT IN ('morning','evening','week','tomorrow') ORDER BY last_at DESC LIMIT 4""",
                ((now - timedelta(days=1)).isoformat(),),
            ):
                lines.append(r["name"] + " · " + r["last_result"][:120])
        if include_workspace and c.source in ("morning","evening","week","tomorrow") and hasattr(self.core,"workspace"):
            from .workspace import state, summary
            settings=(await self.db.run(state))["settings"]
            if settings["sections"] and "briefing" not in settings["disabled"] and ("telegram" not in c.channels or c.recipient==(await self.core.chat.profile.state())["telegram_id"]):
                extra=await self.db.run(lambda conn:summary(conn,settings["sections"],settings["brief"]))
                if extra:
                    lines.append(extra)
                    count+=1
        if c.source == "suggestions":
            expiring = await self.db.fetch_all(
                """SELECT content,valid_to FROM memories
                WHERE status='current' AND valid_to>=? AND valid_to<=? ORDER BY valid_to LIMIT 3""",
                (now.isoformat(), (now + timedelta(days=3)).isoformat()),
            )
            for item in expiring:
                count += 1
                lines.append(
                    f"Память · до {item['valid_to'][:10]} · {clean(item['content'])[:100]}"
                )
        if c.source == "suggestions" and count:
            lines.append("Предложение · проверьте указанные сроки. Изменений нет.")
        return {"value": count, "summary": "\n".join(lines)[:2600]}, "\n".join(lines)[:2600]

    async def read(self, c, now):
        source = c.source
        if source in ("local_file","local_folder"):
            from .attachment_sources import report
            return await report(self.core,c)
        unit = c.unit
        if source in (
            "morning",
            "evening",
            "week",
            "tomorrow",
            "tasks",
            "overdue",
            "deadlines",
            "calendar",
            "suggestions",
        ):
            return await self.briefing(c, now)
        if source == "reminder":
            value = c.instruction or c.name
        elif source == "disk":
            value = round(shutil.disk_usage(self.db.path.parent).free / 2**30, 2)
            unit = "ГиБ"
        elif source in ("cpu", "ram"):
            value = (
                await asyncio.to_thread(psutil.cpu_percent, 0.2)
                if source == "cpu"
                else psutil.virtual_memory().percent
            )
            unit = "%"
        elif source == "core":
            value = bool(await self.db.fetch_one("SELECT 1"))
        elif source == "bionic":
            value = (await self.core.llm.health())["available"]
        elif source == "backup":
            files = await asyncio.to_thread(self.core.storage._backup_files)
            value = round((now.timestamp() - files[0].stat().st_mtime) / 3600, 1) if files else None
            if value is None:
                raise RuleError("Резервных копий пока нет")
            unit = "ч с последней копии"
        elif source == "integrations":
            value = [
                r["name"] + " · " + r["state"]
                for r in await self.db.fetch_all(
                    "SELECT name,state FROM integrations WHERE enabled=1 ORDER BY id"
                )
            ]
        elif source == "outbox":
            value = (
                await self.db.fetch_one(
                    "SELECT count(*) n FROM telegram_outbox WHERE status IN ('pending','retry_wait','failed')"
                )
            )["n"]
        elif source == "memory":
            rows = await self.db.fetch_all(
                """SELECT content FROM memories WHERE status='current' AND instr(content,?)>0 ORDER BY updated_at DESC LIMIT 5""",
                (c.endpoint,),
            )
            value = [clean(r["content"])[:200] for r in rows]
        elif source == "mcp":
            result = await self.core.tools.execute(
                c.tool, c.arguments, ToolContext(transport="automation", agent_id=c.agent)
            )
            raw = result.get("result") or {}
            if not result.get("ok") or raw.get("isError"):
                raise RuleError("Не удалось получить данные MCP")
            value = extract(c, raw.get("structuredContent") or raw)
        else:
            try:
                value = await self.remote(c, now)
            except (aiohttp.ClientConnectionError, TimeoutError, OSError) as exc:
                if source != "http" or isinstance(exc, aiohttp.ClientSSLError):
                    raise RuleError("Не удалось подключиться к источнику") from exc
                value = False
        data = value if isinstance(value, dict) else {"value": value, "unit": unit}
        display = data["value"]
        if isinstance(display, list):
            display = "\n".join(map(str, display[:8])) or "Нет записей"
        elif isinstance(display, bool):
            display = "Доступен" if display else "Недоступен"
        return data, clean(f"{display} {data['unit']}")
