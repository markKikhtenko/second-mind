"""On-demand checks and strictly projected aggregates for the loopback API."""

import asyncio
import time
from datetime import UTC, datetime, timedelta
from uuid import uuid4

from fastapi import HTTPException, Response

from .db import MIGRATIONS
from .diagnostic_log import COMPONENTS, LEVELS, PERIODS, timestamp
from .diagnostic_probes import runtime_checks, telegram_check, test_generation
from .diagnostic_report import archive, base_report
from .perception import ocr_info


def local_checks(core):
    cfg = core.settings
    speech = core.speech.status()
    whisper = {"state": "ok", "loaded": bool(speech["loaded"]), "loading": bool(speech["loading"])}
    if not cfg.whisper_model:
        whisper.update(state="unset")
    elif speech["error"]:
        whisper.update(state="error", code="failed")
    elif not speech["runtime"]["faster_whisper"] or not speech["runtime"]["pyav"]:
        whisper.update(state="offline", code="dependency")
    elif speech["loading"]:
        whisper.update(state="warning", code="loading")
    try:
        ocr_info()
        ocr = {"state": "ok"}
    except (OSError, ValueError, ImportError, RuntimeError):
        ocr = {"state": "offline", "code": "dependency"}
    backup = {"state": "disabled"}
    if cfg.automatic_backups:
        try:
            files = core.storage._backup_files()
            age = time.time() - files[0].stat().st_mtime if files else None
            backup = {
                "state": "ok",
                "count": len(files),
                "age_seconds": int(age) if age is not None else None,
            }
            if age is None or age > cfg.backup_interval_hours * 3600 + 900:
                backup.update(state="warning", code="overdue")
        except OSError:
            backup = {"state": "error", "code": "failed"}
    return dict(whisper=whisper, ocr=ocr, backup=backup)


def integration_state(rows):
    if not rows or all(r["state"] == "not_configured" for r in rows):
        return {"state": "unset"}
    enabled = [r for r in rows if r["enabled"]]
    if not enabled:
        return {"state": "disabled"}
    connected = sum(r["state"] == "connected" for r in enabled)
    result = dict(state="ok", enabled=len(enabled), connected=connected)
    if connected < len(enabled):
        auth = any(r["state"] == "authorization_required" for r in enabled)
        result.update(
            state="warning" if connected or auth else "offline",
            code="access" if auth else "connection",
        )
    return result


async def database_checks(core, report):
    checks = report["components"]
    db = core.db
    migrations = await db.fetch_all("SELECT version FROM schema_migrations")
    expected = {version for version, _ in MIGRATIONS}
    applied = {r["version"] for r in migrations if type(r["version"]) is int}
    report["migrations"] = {
        "expected": max(expected),
        "applied": len(applied),
        "missing": sorted(expected - applied),
        "unexpected": len(applied - expected),
    }
    checks["sqlite"] = (
        {"state": "ok"} if applied == expected else {"state": "error", "code": "migration"}
    )
    since = (datetime.now(UTC) - timedelta(minutes=report["minutes"])).isoformat()
    report["requests"] = await db.fetch_one(
        """
        SELECT COUNT(*) AS total, COUNT(*) FILTER(WHERE status='failed') AS failed,
        COUNT(*) FILTER(WHERE status='timeout') AS timeouts, ROUND(AVG(duration_ms),1) AS avg_ms,
        MAX(CAST(duration_ms AS INTEGER)) AS max_ms,
        COUNT(*) FILTER(WHERE action!='chat') AS fast_commands
        FROM execution_log WHERE created_at>=? AND
          (action='chat' OR CASE WHEN json_valid(details_json)
             THEN json_extract(details_json,'$.route')='fast' ELSE 0 END)""",
        (since,),
    )
    report["requests"].update(
        await db.fetch_one(
            """
        SELECT TOTAL(llm_calls) AS llm_calls, TOTAL(prompt_tokens) AS prompt_tokens,
        TOTAL(completion_tokens) AS completion_tokens FROM agent_runs WHERE started_at>=?""",
            (since,),
        )
    )
    rows = await db.fetch_all("SELECT provider,enabled,state FROM integrations")
    for key, provider in (("calendar", "google_calendar"), ("mcp", "mcp")):
        checks[key] = integration_state([r for r in rows if r["provider"] == provider])
    index = await core.memory_engine.index_status()
    report["index"] = {
        key: index[key]
        for key in (
            "enabled",
            "paused",
            "indexed",
            "dimension",
            "compatible",
            "pending",
            "processing",
            "errors",
        )
        if type(index.get(key)) in (bool, int)
    }
    queues = await db.fetch_one("""
        SELECT (SELECT COUNT(*) FROM inbox WHERE transport='telegram'
            AND processing_status IN ('pending','network_failed','processing')) AS telegram_in,
            (SELECT COUNT(*) FROM inbox WHERE transport='telegram' AND processing_status='failed') AS telegram_failed,
            (SELECT COUNT(*) FROM automation_event_queue) AS events,
            (SELECT COUNT(*) FROM automation_runs WHERE status='queued') AS automations,
            (SELECT COUNT(*) FROM automations WHERE status='attention') AS attention,
            (SELECT COUNT(*) FROM automations WHERE status='active') AS active""")
    outbox = await core.telegram_outbox.metrics()
    queues.update(
        chat=core.chat.status()["queue_depth"],
        index=index["pending"],
        outbox=int(outbox["queued"] or 0),
        outbox_failed=int(outbox["failed"] or 0),
    )
    report["queues"] = queues
    tg = checks["telegram"]
    tg.update(
        inbox=queues["telegram_in"],
        inbox_failed=queues["telegram_failed"],
        outbox=queues["outbox"],
        failed=queues["outbox_failed"],
        unsent=queues["outbox"] + queues["outbox_failed"],
        last_delivery=timestamp(outbox["last_delivered_at"]),
    )
    if tg["state"] == "ok" and (tg["failed"] or tg["inbox_failed"]):
        tg.update(state="warning", code="delivery" if tg["failed"] else "queue")
    try:
        enabled = (await core.automations.options()).enabled
    except ValueError:
        enabled = None
    checks["automations"] = {"state": "ok" if enabled else "disabled"}
    if enabled is None:
        checks["automations"].update(state="error", code="probe")
    if enabled and queues["attention"]:
        checks["automations"].update(state="warning", code="queue")
    checks["queues"] = {"state": "ok"}
    if index["enabled"] and not index["paused"] and (index["errors"] or not index["compatible"]):
        checks["queues"].update(state="warning", code="queue")


async def log_checks(core, checks):
    operation = uuid4().hex
    for part, result in checks.items():
        if result.get("code") and not (
            part in {"llm", "vision", "embedding"}
            and result["code"] == checks.get("runtime", {}).get("code")
        ):
            level = (
                "warning"
                if result["state"] == "warning"
                else "critical"
                if part == "sqlite"
                else "error"
            )
            await core.logs.errors.record(part, result["code"], level, operation)


async def snapshot(core, minutes, desktop_version=None, qt_version=None, *, record=False):
    cfg = core.settings
    report, local, models, tg = await asyncio.gather(
        asyncio.to_thread(base_report, cfg.data_dir, minutes, desktop_version, qt_version),
        asyncio.to_thread(local_checks, core),
        runtime_checks(core),
        telegram_check(core),
        return_exceptions=True,
    )
    if isinstance(report, BaseException):
        raise report
    checks = report["components"]
    for group, keys in (
        (local, ("ocr", "whisper", "backup")),
        (models, ("runtime", "llm", "vision", "embedding")),
        (tg, ("telegram",)),
    ):
        if isinstance(group, BaseException):
            checks.update({key: {"state": "error", "code": "probe"} for key in keys})
        elif keys == ("telegram",):
            checks["telegram"] = tg
        else:
            checks.update(group)
    report["configuration"] = {
        key: getattr(cfg, key)
        for key in (
            "llm_warmup_on_start",
            "llm_timeout_seconds",
            "embedding_auto_index",
            "embedding_index_paused",
            "automatic_backups",
            "backup_interval_hours",
            "automatic_update_checks",
            "telegram_enabled",
        )
        if type(getattr(cfg, key)) in (bool, int, float)
    }
    report["configuration"]["telegram_proxy_enabled"] = cfg.telegram_proxy_mode != "direct"
    load = core.llm.last_warmup or {}
    warmup = core.llm_warmup_status.get("status")
    report["loading"] = {
        "warmup": warmup
        if warmup in ("idle", "disabled", "loaded", "loading", "failed")
        else "unknown",
        **{
            k: load[k]
            for k in ("already_loaded", "model_load_ms", "runtime_load_ms")
            if type(load.get(k)) in (bool, int)
        },
    }
    update = core.updates.status()
    if update.get("phase") in ("idle", "checking", "downloading", "cancelled", "failed", "ready"):
        report["update"]["phase"] = update["phase"]
    if update.get("phase") == "failed":
        checks["updates"] = {"state": "error", "code": "failed"}
    try:
        async with asyncio.timeout(12):
            await database_checks(core, report)
    except Exception:
        checks["sqlite"] = {"state": "error", "code": "probe"}
        for part in ("calendar", "mcp", "automations", "queues"):
            checks.setdefault(part, {"state": "offline", "code": "probe"})
    if record:
        await log_checks(core, checks)
    cutoff = datetime.now(UTC) - timedelta(minutes=minutes)
    report["explicit_tests"] = {}
    for name in ("generation", "get_me"):
        result = core.last_diagnostic_tests.get(name, {})
        when = timestamp(result.get("time"))
        if not when or datetime.fromisoformat(when) < cutoff:
            continue
        if result.get("state") not in ("ok", "offline", "error", "warning"):
            continue
        report["explicit_tests"][name] = {
            "time": when,
            "state": result["state"],
            **{
                key: result[key]
                for key in (
                    "elapsed_ms",
                    "prompt_tokens",
                    "completion_tokens",
                    "total_tokens",
                    "tokens_per_second",
                    "effective_tokens_per_second",
                )
                if type(result.get(key)) in (int, float)
            },
        }
    report["errors"] = await core.logs.errors.groups(minutes)
    return report


def register_diagnostics(router, core):
    def validate(minutes):
        if minutes not in PERIODS:
            raise HTTPException(422, "Неизвестный период")

    @router.post("/diagnostics/check")
    async def check(
        minutes: int = 60, desktop_version: str | None = None, qt_version: str | None = None
    ):
        validate(minutes)
        return await snapshot(core, minutes, desktop_version, qt_version, record=True)

    @router.post("/diagnostics/report")
    async def report(
        minutes: int = 60, desktop_version: str | None = None, qt_version: str | None = None
    ):
        validate(minutes)
        data = await snapshot(core, minutes, desktop_version, qt_version)
        return Response(await asyncio.to_thread(archive, data), media_type="application/zip")

    @router.get("/diagnostics/errors")
    async def errors(minutes: int = 60, component: str | None = None, level: str | None = None):
        validate(minutes)
        if (component and component not in COMPONENTS) or (level and level not in LEVELS):
            raise HTTPException(422, "Неизвестный фильтр")
        return await core.logs.errors.groups(minutes, component, level)

    @router.post("/diagnostics/runtime")
    async def runtime():
        result = await runtime_checks(core, include_embedding=False)
        await log_checks(core, result)
        return result

    @router.post("/diagnostics/generate")
    async def generation():
        result = await test_generation(core)
        core.last_diagnostic_tests["generation"] = dict(result, time=datetime.now(UTC).isoformat())
        await log_checks(core, {"llm": result})
        return result
