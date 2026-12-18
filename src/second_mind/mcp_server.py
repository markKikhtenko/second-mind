from __future__ import annotations

import asyncio
import time
from typing import Any

from mcp.server.mcpserver import MCPServer

from . import workspace_models as workspace
from .automation_catalog import READS, WRITES
from .automation_rules import Automation
from .container import Container
from .tools import ToolContext

mcp = MCPServer(
    "Second Mind",
    instructions="Local tasks, memory, notes, reminders, documents and authorized integrations",
)
_container: Container | None = None
_lock = asyncio.Lock()


async def container() -> Container:
    global _container
    if _container is None:
        async with _lock:
            if _container is None:
                value = Container()
                await value.db.initialize()
                await value.agent_engine.initialize()
                _container = value
    return _container


async def execute(name: str, arguments: dict[str, Any]) -> dict[str, Any]:
    value = await container()
    if isinstance(arguments.get("config"), Automation):
        arguments["config"] = arguments["config"].model_dump(mode="json")
    return await value.tools.execute(
        name,
        arguments,
        ToolContext(
            transport="mcp",
            agent_id="workspace"
            if name in value.tools.workspace_names
            else "automation"
            if name in READS + WRITES
            else "personal",
            allow_external=False,
        ),
    )


_pending_reads: dict[str, float] = {}


@mcp.tool()
async def workspace_result(approval_id: str) -> dict[str, Any]:
    """Collect a single approved read in this session within five minutes."""
    if _pending_reads.get(approval_id, 0) < time.monotonic():
        return {"ok": False, "error": "Unknown or expired request"}
    core = await container()
    item = await core.agent_engine.get_approval(approval_id)
    if (
        not item
        or item["transport"] != "mcp"
        or item["tool_name"] not in workspace.READ
        or item["status"] != "approved"
    ):
        return {"ok": False, "error": "Read not approved"}
    if not _pending_reads.pop(approval_id, None):
        return {"ok": False, "error": "Already collected"}
    return await core.tools.execute(
        item["tool_name"],
        item["arguments"],
        ToolContext(transport="mcp", agent_id="workspace", confirmed_action_id=approval_id),
    )


def register_workspace(name, schema):
    async def call(payload):
        result = await execute(name, payload.model_dump(mode="json"))
        if result.get("requires_confirmation") and name in workspace.READ:
            if len(_pending_reads) >= 128:
                _pending_reads.pop(next(iter(_pending_reads)))
            _pending_reads[result["approval_id"]] = time.monotonic() + 300
            result["message"] = "Approve in Desktop, then call workspace_result in this session."
        return result

    call.__name__ = name
    call.__annotations__ = {"payload": schema, "return": dict[str, Any]}
    call.__doc__ = name.replace("_", " ") + ". Requires owner approval in Desktop."
    mcp.tool()(call)


for operation, model in (workspace.READ | workspace.WRITE).items():
    if operation != "get_workspace":
        register_workspace(operation, model)


@mcp.tool()
async def list_automations() -> dict[str, Any]:
    """List automations."""
    return await execute(
        "list_automations",
        locals(),
    )


@mcp.tool()
async def search_automations(query: str) -> dict[str, Any]:
    """Search automations."""
    return await execute(
        "search_automations",
        locals(),
    )


@mcp.tool()
async def get_automation(id: str) -> dict[str, Any]:
    """Get automation."""
    return await execute(
        "get_automation",
        locals(),
    )


@mcp.tool()
async def get_automation_history(id: str) -> dict[str, Any]:
    """Get automation history."""
    return await execute(
        "get_automation_history",
        locals(),
    )


@mcp.tool()
async def get_upcoming_runs() -> dict[str, Any]:
    """Get upcoming runs."""
    return await execute(
        "get_upcoming_runs",
        locals(),
    )


@mcp.tool()
async def get_notifications() -> dict[str, Any]:
    """Get notifications."""
    return await execute(
        "get_notifications",
        locals(),
    )


@mcp.tool()
async def get_daily_briefing() -> dict[str, Any]:
    """Get daily briefing."""
    return await execute(
        "get_daily_briefing",
        locals(),
    )


@mcp.tool()
async def get_weekly_review() -> dict[str, Any]:
    """Get weekly review."""
    return await execute(
        "get_weekly_review",
        locals(),
    )


@mcp.tool()
async def check_source_status(id: str) -> dict[str, Any]:
    """Check source status."""
    return await execute(
        "check_source_status",
        locals(),
    )


@mcp.tool()
async def create_automation(config: Automation) -> dict[str, Any]:
    """Create automation. Requires owner confirmation."""
    return await execute(
        "create_automation",
        locals(),
    )


@mcp.tool()
async def update_automation(id: str, config: Automation) -> dict[str, Any]:
    """Update automation. Requires owner confirmation."""
    return await execute(
        "update_automation",
        locals(),
    )


@mcp.tool()
async def pause_automation(id: str, until: str | None = None) -> dict[str, Any]:
    """Pause automation. Requires owner confirmation."""
    return await execute(
        "pause_automation",
        locals(),
    )


@mcp.tool()
async def resume_automation(id: str) -> dict[str, Any]:
    """Resume automation. Requires owner confirmation."""
    return await execute(
        "resume_automation",
        locals(),
    )


@mcp.tool()
async def run_automation(id: str) -> dict[str, Any]:
    """Run automation. Requires owner confirmation."""
    return await execute(
        "run_automation",
        locals(),
    )


@mcp.tool()
async def cancel_automation_run(id: str) -> dict[str, Any]:
    """Cancel automation run. Requires owner confirmation."""
    return await execute(
        "cancel_automation_run",
        locals(),
    )


@mcp.tool()
async def archive_automation(id: str) -> dict[str, Any]:
    """Archive automation. Requires owner confirmation."""
    return await execute(
        "archive_automation",
        locals(),
    )


@mcp.tool()
async def mark_notification_read(id: str) -> dict[str, Any]:
    """Mark notification read. Requires owner confirmation."""
    return await execute(
        "mark_notification_read",
        locals(),
    )


@mcp.tool()
async def create_task(
    title: str,
    description: str = "",
    priority: int = 0,
    project_id: str | None = None,
    due_at: str | None = None,
    due_date: str | None = None,
) -> dict[str, Any]:
    """Create an actionable task."""
    return await execute("create_task", locals())


@mcp.tool()
async def update_task(
    task_id: str,
    title: str | None = None,
    description: str | None = None,
    status: str | None = None,
    priority: int | None = None,
    due_at: str | None = None,
    due_date: str | None = None,
) -> dict[str, Any]:
    """Update an existing task."""
    return await execute("update_task", locals())


@mcp.tool()
async def get_tasks(status: str | None = None, limit: int = 20) -> dict[str, Any]:
    """List tasks, optionally filtered by status."""
    return await execute("get_tasks", locals())


@mcp.tool()
async def search_tasks(
    query: str,
    status: str | None = None,
    include_completed: bool = False,
    limit: int = 10,
) -> dict[str, Any]:
    """Find existing tasks by their title or description before changing them."""
    return await execute("search_tasks", locals())


@mcp.tool()
async def complete_task(task_id: str) -> dict[str, Any]:
    """Mark a task completed."""
    return await execute("complete_task", locals())


@mcp.tool()
async def save_memory(
    content: str, kind: str = "fact", source_ref: str | None = None
) -> dict[str, Any]:
    """Save a durable fact, preference, entity or summary."""
    return await execute("save_memory", locals())


@mcp.tool()
async def search_memory(
    query: str = "", kind: str | None = None, limit: int = 10
) -> dict[str, Any]:
    """Search local long-term memory."""
    return await execute("search_memory", locals())


@mcp.tool()
async def semantic_search(
    query: str, limit: int = 8, entity_id: str | None = None, include_documents: bool = True
) -> dict[str, Any]:
    """Search local memory and document chunks by meaning with lexical fallback."""
    return await execute("semantic_search", locals())


@mcp.tool()
async def hybrid_search(
    query: str, limit: int = 8, entity_id: str | None = None, include_documents: bool = True
) -> dict[str, Any]:
    """Combine exact, FTS5, lexical, entity and compatible vector results."""
    return await execute("hybrid_search", locals())


@mcp.tool()
async def update_memory(
    memory_id: str, content: str | None = None, kind: str | None = None
) -> dict[str, Any]:
    """Correct an existing memory."""
    return await execute("update_memory", locals())


@mcp.tool()
async def archive_memory(memory_id: str, reason: str = "user_request") -> dict[str, Any]:
    """Archive a memory without physically deleting its history."""
    return await execute("archive_memory", locals())


@mcp.tool()
async def get_memory_history(memory_id: str) -> dict[str, Any]:
    """Read previous versions of a memory."""
    return await execute("get_memory_history", locals())


@mcp.tool()
async def search_entities(
    query: str = "", entity_type: str | None = None, limit: int = 20
) -> dict[str, Any]:
    """Search the local entity registry by canonical name or alias."""
    return await execute("search_entities", locals())


@mcp.tool()
async def get_entity(entity_id: str) -> dict[str, Any]:
    """Get an entity card with linked knowledge and relationships."""
    return await execute("get_entity", locals())


@mcp.tool()
async def create_entity(
    name: str,
    entity_type: str,
    description: str = "",
    aliases: list[str] | None = None,
    attributes: dict[str, Any] | None = None,
) -> dict[str, Any]:
    """Create an entity after backend resolution and deduplication."""
    return await execute(
        "create_entity",
        {
            "name": name,
            "entity_type": entity_type,
            "description": description,
            "aliases": aliases or [],
            "attributes": attributes or {},
        },
    )


@mcp.tool()
async def update_entity(
    entity_id: str,
    name: str | None = None,
    description: str | None = None,
    aliases: list[str] | None = None,
    attributes: dict[str, Any] | None = None,
) -> dict[str, Any]:
    """Update an entity while retaining its change history."""
    return await execute("update_entity", locals())


@mcp.tool()
async def link_entities(
    source_entity_id: str,
    target_entity_id: str,
    relationship_type: str,
    description: str = "",
    source_memory_id: str | None = None,
) -> dict[str, Any]:
    """Create a typed relationship backed by explicit evidence."""
    return await execute("link_entities", locals())


@mcp.tool()
async def get_related_memory(entity_id: str, limit: int = 20) -> dict[str, Any]:
    """Get knowledge linked to one entity."""
    return await execute("get_related_memory", locals())


@mcp.tool()
async def create_note(content: str, source_ref: str | None = None) -> dict[str, Any]:
    """Create a local note."""
    return await execute("create_note", locals())


@mcp.tool()
async def search_notes(query: str = "", limit: int = 10) -> dict[str, Any]:
    """Search local notes."""
    return await execute("search_notes", {"query": query, "kind": "note", "limit": limit})


@mcp.tool()
async def create_reminder(
    text: str,
    due_at: str,
    target_transport: str = "desktop",
    target_user_id: str | None = None,
) -> dict[str, Any]:
    """Create a scheduled reminder."""
    return await execute("create_reminder", locals())


@mcp.tool()
async def get_projects(limit: int = 50) -> dict[str, Any]:
    """List local projects."""
    return await execute("get_projects", locals())


@mcp.tool()
async def search_documents(query: str, limit: int = 10) -> dict[str, Any]:
    """Search text extracted from local documents."""
    return await execute("search_documents", locals())


@mcp.tool()
async def get_document_chunks(document_id: str, limit: int = 100) -> dict[str, Any]:
    """Read indexed document chunks with page and section provenance."""
    return await execute("get_document_chunks", locals())


@mcp.tool()
async def get_knowledge_summary(entity_id: str | None = None) -> dict[str, Any]:
    """Get knowledge-base statistics or a complete entity card."""
    return await execute("get_knowledge_summary", locals())


@mcp.tool()
async def send_telegram_message(user_id: str, text: str) -> dict[str, Any]:
    """Send a message to an allowlisted Telegram user."""
    return await execute("send_telegram_message", locals())


@mcp.tool()
async def list_calendars() -> dict[str, Any]:
    """List authorized Google calendars."""
    return await execute("integration__google_calendar__list_calendars", {})


@mcp.tool()
async def list_calendar_events(
    calendar_id: str = "primary",
    range_expression: str | None = None,
    time_min: str | None = None,
    time_max: str | None = None,
    limit: int = 250,
) -> dict[str, Any]:
    """List events for an explicit backend-resolved period."""
    return await execute("integration__google_calendar__list_events", locals())


@mcp.tool()
async def search_calendar_events(
    query: str,
    calendar_id: str = "primary",
    range_expression: str | None = None,
    time_min: str | None = None,
    time_max: str | None = None,
    limit: int = 50,
) -> dict[str, Any]:
    """Search existing events before changing or deleting one."""
    return await execute("integration__google_calendar__search_events", locals())


@mcp.tool()
async def get_calendar_event(event_id: str, calendar_id: str = "primary") -> dict[str, Any]:
    """Get one current event by an ID returned from search."""
    return await execute("integration__google_calendar__get_event", locals())


@mcp.tool()
async def create_calendar_event(
    summary: str,
    calendar_id: str = "primary",
    start_expression: str | None = None,
    start: str | None = None,
    end: str | None = None,
    duration_minutes: int | None = None,
    all_day: bool = False,
    description: str | None = None,
    location: str | None = None,
    recurrence: list[str] | None = None,
    idempotency_key: str | None = None,
) -> dict[str, Any]:
    """Create an event only with an explicit or configured duration."""
    return await execute("integration__google_calendar__create_event", locals())


@mcp.tool()
async def update_calendar_event(
    event_id: str,
    calendar_id: str = "primary",
    summary: str | None = None,
    start_expression: str | None = None,
    start: str | None = None,
    end: str | None = None,
    duration_minutes: int | None = None,
    description: str | None = None,
    location: str | None = None,
    etag: str | None = None,
) -> dict[str, Any]:
    """Update an existing event found through search."""
    return await execute("integration__google_calendar__update_event", locals())


@mcp.tool()
async def delete_calendar_event(
    event_id: str,
    calendar_id: str = "primary",
    etag: str | None = None,
) -> dict[str, Any]:
    """Delete an existing event through backend confirmation policy."""
    return await execute("integration__google_calendar__delete_event", locals())


@mcp.tool()
async def get_free_busy(
    calendar_ids: list[str],
    range_expression: str | None = None,
    time_min: str | None = None,
    time_max: str | None = None,
) -> dict[str, Any]:
    """Read free/busy ranges from Google Calendar."""
    return await execute("integration__google_calendar__free_busy", locals())


@mcp.tool()
async def find_available_slots(
    calendar_ids: list[str],
    duration_minutes: int,
    range_expression: str | None = None,
    time_min: str | None = None,
    time_max: str | None = None,
    workday_start: str | None = None,
    workday_end: str | None = None,
    limit: int = 20,
) -> dict[str, Any]:
    """Calculate available slots in configured working hours."""
    return await execute("integration__google_calendar__available_slots", locals())


@mcp.tool()
async def list_attachments(query: str = "") -> dict[str, Any]:
    """List attachments with local user approval."""
    return await execute("list_attachments", locals())


@mcp.tool()
async def search_attachments(query: str = "") -> dict[str, Any]:
    """Search attachments with local user approval."""
    return await execute("search_attachments", locals())


@mcp.tool()
async def get_attachment(attachment_id: str) -> dict[str, Any]:
    """Get attachment with local user approval."""
    return await execute("get_attachment", locals())


@mcp.tool()
async def get_ocr_result(attachment_id: str, number: int = 1) -> dict[str, Any]:
    """Get ocr result with local user approval."""
    return await execute("get_ocr_result", locals())


@mcp.tool()
async def get_document_page(attachment_id: str, number: int = 1) -> dict[str, Any]:
    """Get document page with local user approval."""
    return await execute("get_document_page", locals())


@mcp.tool()
async def get_visual_evidence(attachment_id: str) -> dict[str, Any]:
    """Get visual evidence with local user approval."""
    return await execute("get_visual_evidence", locals())


@mcp.tool()
async def extract_document_tables(attachment_id: str, number: int = 1) -> dict[str, Any]:
    """Extract document tables with local user approval."""
    return await execute("extract_document_tables", locals())


@mcp.tool()
async def search_document_content(query: str = "") -> dict[str, Any]:
    """Search document content with local user approval."""
    return await execute("search_document_content", locals())


@mcp.tool()
async def get_model_capabilities() -> dict[str, Any]:
    """Get model capabilities with local user approval."""
    return await execute("get_model_capabilities", locals())


@mcp.tool()
async def get_model_status() -> dict[str, Any]:
    """Get model status with local user approval."""
    return await execute("get_model_status", locals())


@mcp.tool()
async def compare_images(ids: list[str], question: str = "") -> dict[str, Any]:
    """Compare images with local user approval."""
    return await execute("compare_images", locals())


@mcp.tool()
async def analyze_image(attachment_id: str) -> dict[str, Any]:
    """Analyze image with local user approval."""
    return await execute("analyze_image", locals())


@mcp.tool()
async def extract_image_text(attachment_id: str) -> dict[str, Any]:
    """Extract image text with local user approval."""
    return await execute("extract_image_text", locals())


@mcp.tool()
async def analyze_document(attachment_id: str) -> dict[str, Any]:
    """Analyze document with local user approval."""
    return await execute("analyze_document", locals())


@mcp.tool()
async def reprocess_attachment(attachment_id: str) -> dict[str, Any]:
    """Reprocess attachment with local user approval."""
    return await execute("reprocess_attachment", locals())


@mcp.tool()
async def index_attachment(attachment_id: str) -> dict[str, Any]:
    """Index attachment with local user approval."""
    return await execute("index_attachment", locals())


@mcp.tool()
async def link_attachment_to_entity(attachment_id: str, entity_id: str) -> dict[str, Any]:
    """Link attachment to entity with local user approval."""
    return await execute("link_attachment_to_entity", locals())


def main() -> None:
    mcp.run(transport="stdio")


if __name__ == "__main__":
    main()
