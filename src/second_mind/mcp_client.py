from __future__ import annotations

import asyncio
import hashlib
import json
import re
import time
import uuid
from collections.abc import Awaitable, Callable
from contextlib import AsyncExitStack
from datetime import UTC, datetime
from typing import Any
from urllib.parse import urlsplit

import httpx2
from mcp import Client, StdioServerParameters
from mcp.client.streamable_http import streamable_http_client

from .config import SecretStore
from .db import Database


def utcnow() -> str:
    return datetime.now(UTC).isoformat()


def _json(value: Any) -> str:
    return json.dumps(value, ensure_ascii=False, default=str)


def _decode(row: dict[str, Any]) -> dict[str, Any]:
    result = dict(row)
    for field in ("args_json", "env_json"):
        if field in result:
            result[field.removesuffix("_json")] = json.loads(result.pop(field) or "[]")
    result["enabled"] = bool(result.get("enabled"))
    result["executable_approved"] = bool(result.get("executable_approved"))
    return result


def _slug(value: str) -> str:
    normalized = re.sub(r"[^a-z0-9_]+", "_", value.casefold().replace("-", "_"))
    return normalized.strip("_")[:64] or "tool"


def namespaced_tool_id(server_id: str, remote_name: str) -> str:
    return f"mcp__{_slug(server_id)}__{_slug(remote_name)}"[:128]


class MCPConnection:
    def __init__(self, server: dict[str, Any], secrets_store: SecretStore) -> None:
        self.server = server
        self.secrets = secrets_store
        self.stack: AsyncExitStack | None = None
        self.client: Client | None = None
        self.connected_at: str | None = None
        self.discovery_hash: str | None = None

    def _environment(self) -> dict[str, str]:
        resolved: dict[str, str] = {}
        for key, value in (self.server.get("env") or {}).items():
            if not re.fullmatch(r"[A-Za-z_][A-Za-z0-9_]*", str(key)):
                raise ValueError(f"Invalid environment variable name: {key}")
            if isinstance(value, dict) and value.get("secret"):
                secret = self.secrets.get(str(value["secret"]))
                if secret is None:
                    raise PermissionError(f"Secret is not configured for {key}")
                resolved[str(key)] = secret
            elif isinstance(value, str):
                resolved[str(key)] = value
            else:
                raise ValueError(f"Invalid environment value for {key}")
        return resolved

    async def open(self) -> None:
        if self.client is not None:
            return
        stack = AsyncExitStack()
        try:
            if self.server["transport"] == "stdio":
                if not self.server.get("executable_approved"):
                    raise PermissionError(
                        "Launching this local MCP executable requires explicit approval"
                    )
                command = str(self.server.get("command") or "").strip()
                if not command:
                    raise ValueError("MCP stdio command is required")
                params = StdioServerParameters(
                    command=command,
                    args=[str(value) for value in self.server.get("args") or []],
                    env=self._environment() or None,
                    cwd=self.server.get("cwd") or None,
                )
                client = Client(
                    params,
                    read_timeout_seconds=float(self.server.get("timeout_seconds") or 60),
                    raise_exceptions=True,
                )
            else:
                url = str(self.server.get("url") or "").strip()
                parsed = urlsplit(url)
                loopback = parsed.hostname in {"127.0.0.1", "localhost", "::1"}
                if parsed.scheme not in ({"http", "https"} if loopback else {"https"}):
                    raise ValueError("Remote MCP URLs must use HTTPS; HTTP is loopback-only")
                if parsed.username or parsed.password:
                    raise ValueError("Credentials must not be embedded in an MCP URL")
                headers: dict[str, str] = {}
                if self.server.get("auth_type") == "bearer":
                    token = self.secrets.get(f"mcp.{self.server['id']}.bearer_token")
                    if not token:
                        raise PermissionError("MCP bearer token is not configured")
                    headers["Authorization"] = f"Bearer {token}"
                timeout = float(self.server.get("timeout_seconds") or 60)
                http_client = await stack.enter_async_context(
                    httpx2.AsyncClient(
                        headers=headers,
                        timeout=httpx2.Timeout(timeout, connect=min(timeout, 30)),
                        follow_redirects=False,
                        trust_env=False,
                    )
                )
                transport = streamable_http_client(url, http_client=http_client)
                client = Client(
                    transport,
                    read_timeout_seconds=timeout,
                    raise_exceptions=True,
                )
            self.client = await stack.enter_async_context(client)
            self.stack = stack
            self.connected_at = utcnow()
        except Exception:
            await stack.aclose()
            raise

    async def close(self) -> None:
        stack, self.stack = self.stack, None
        self.client = None
        if stack:
            await stack.aclose()

    async def discover(self) -> dict[str, Any]:
        if self.client is None:
            await self.open()
        assert self.client is not None
        tools: list[dict[str, Any]] = []
        cursor: str | None = None
        seen_cursors: set[str] = set()
        while True:
            result = await self.client.list_tools(cursor=cursor, cache_mode="refresh")
            tools.extend(item.model_dump(mode="json", by_alias=True) for item in result.tools)
            if len(tools) > 1000:
                raise ValueError("MCP server exposes more than 1000 tools")
            cursor = result.next_cursor
            if not cursor:
                break
            if cursor in seen_cursors:
                raise ValueError("MCP server returned a repeated pagination cursor")
            seen_cursors.add(cursor)

        resources: list[dict[str, Any]] = []
        if self.client.server_capabilities.resources is not None:
            cursor = None
            seen_cursors.clear()
            while True:
                result = await self.client.list_resources(cursor=cursor, cache_mode="refresh")
                resources.extend(
                    item.model_dump(mode="json", by_alias=True) for item in result.resources
                )
                cursor = result.next_cursor
                if not cursor:
                    break
                if cursor in seen_cursors or len(resources) > 5000:
                    raise ValueError("Invalid or excessive MCP resource pagination")
                seen_cursors.add(cursor)

        prompts: list[dict[str, Any]] = []
        if self.client.server_capabilities.prompts is not None:
            cursor = None
            seen_cursors.clear()
            while True:
                result = await self.client.list_prompts(cursor=cursor, cache_mode="refresh")
                prompts.extend(
                    item.model_dump(mode="json", by_alias=True) for item in result.prompts
                )
                cursor = result.next_cursor
                if not cursor:
                    break
                if cursor in seen_cursors or len(prompts) > 1000:
                    raise ValueError("Invalid or excessive MCP prompt pagination")
                seen_cursors.add(cursor)
        payload = {
            "protocol_version": self.client.protocol_version,
            "server_info": self.client.server_info.model_dump(mode="json", by_alias=True)
            if self.client.server_info
            else None,
            "capabilities": self.client.server_capabilities.model_dump(
                mode="json", by_alias=True
            ),
            "tools": tools,
            "resources": resources,
            "prompts": prompts,
        }
        self.discovery_hash = hashlib.sha256(
            _json({"tools": tools, "resources": resources, "prompts": prompts}).encode(
                "utf-8"
            )
        ).hexdigest()
        payload["discovery_hash"] = self.discovery_hash
        return payload

    async def call_tool(
        self, remote_name: str, arguments: dict[str, Any], timeout_seconds: float
    ) -> dict[str, Any]:
        if self.client is None:
            await self.open()
        assert self.client is not None
        result = await asyncio.wait_for(
            self.client.call_tool(
                remote_name,
                arguments,
                read_timeout_seconds=timeout_seconds,
            ),
            timeout=timeout_seconds + 1,
        )
        return result.model_dump(mode="json", by_alias=True)


class MCPClientManager:
    """Persistent MCP server configurations and controlled client connections."""

    def __init__(self, db: Database, secrets_store: SecretStore) -> None:
        self.db = db
        self.secrets = secrets_store
        self.connections: dict[str, MCPConnection] = {}
        self.on_tools_changed: Callable[[str], Awaitable[None]] | None = None
        self._locks: dict[str, asyncio.Lock] = {}

    async def list_servers(self) -> list[dict[str, Any]]:
        rows = await self.db.fetch_all(
            """SELECT s.*,i.state,i.enabled,i.last_error,i.last_connected_at
            FROM mcp_servers s JOIN integrations i ON i.id=s.integration_id
            ORDER BY s.name COLLATE NOCASE"""
        )
        result: list[dict[str, Any]] = []
        for row in rows:
            item = _decode(row)
            count = await self.db.fetch_one(
                """SELECT COUNT(*) AS count,SUM(enabled) AS enabled_count
                FROM integration_tools WHERE integration_id=?""",
                (item["integration_id"],),
            )
            item["tool_count"] = int((count or {}).get("count") or 0)
            item["enabled_tool_count"] = int((count or {}).get("enabled_count") or 0)
            result.append(item)
        return result

    async def get_server(self, server_id: str) -> dict[str, Any] | None:
        row = await self.db.fetch_one(
            """SELECT s.*,i.state,i.enabled,i.last_error,i.last_connected_at
            FROM mcp_servers s JOIN integrations i ON i.id=s.integration_id
            WHERE s.id=?""",
            (server_id,),
        )
        return _decode(row) if row else None

    def _protect_env(
        self, server_id: str, env: dict[str, Any]
    ) -> dict[str, str | dict[str, str]]:
        protected: dict[str, str | dict[str, str]] = {}
        for key, value in env.items():
            name = str(key)
            if isinstance(value, dict) and value.get("secret"):
                protected[name] = {"secret": str(value["secret"])}
                continue
            text = str(value)
            if any(marker in name.casefold() for marker in ("token", "secret", "password", "key")):
                secret_name = f"mcp.{server_id}.env.{name}"
                self.secrets.set(secret_name, text)
                protected[name] = {"secret": secret_name}
            else:
                protected[name] = text
        return protected

    async def add_server(self, payload: dict[str, Any], *, imported: bool = False) -> dict[str, Any]:
        server_id = str(payload.get("id") or uuid.uuid4())
        integration_id = f"mcp-{server_id}"
        transport = str(payload.get("transport") or "stdio").replace("streamable-http", "streamable_http")
        if transport not in {"stdio", "streamable_http"}:
            raise ValueError("MCP transport must be stdio or streamable_http")
        name = str(payload.get("name") or server_id).strip()
        if not name:
            raise ValueError("MCP server name is required")
        url = str(payload.get("url") or "").strip() or None
        command = str(payload.get("command") or "").strip() or None
        if transport == "stdio" and not command:
            raise ValueError("A stdio command is required")
        if transport == "streamable_http" and not url:
            raise ValueError("A Streamable HTTP URL is required")
        now = utcnow()
        env = self._protect_env(server_id, dict(payload.get("env") or {}))
        args = [str(value) for value in payload.get("args") or []]
        auth_type = str(payload.get("auth_type") or "none")
        bearer = payload.get("bearer_token")
        if bearer:
            self.secrets.set(f"mcp.{server_id}.bearer_token", str(bearer))
            auth_type = "bearer"
        approved = bool(payload.get("executable_approved")) and not imported
        enabled = bool(payload.get("enabled")) and not imported

        def operation(connection: Any) -> None:
            connection.execute(
                """INSERT INTO integrations(
                    id,provider,name,description,integration_type,state,auth_method,enabled,
                    config_json,permissions_json,timeouts_json,retry_policy_json,metrics_json,
                    created_at,updated_at
                ) VALUES(?,?,?,?,?,?,?,?,?,?,?,?,?,?,?)""",
                (
                    integration_id,
                    "mcp",
                    name,
                    str(payload.get("description") or ""),
                    "mcp_server",
                    "disabled" if not enabled else "unavailable",
                    auth_type,
                    int(enabled),
                    _json({"imported": imported}),
                    _json({"tools": True}),
                    _json({"request_seconds": int(payload.get("timeout_seconds") or 60)}),
                    _json({"max_attempts": 2}),
                    "{}",
                    now,
                    now,
                ),
            )
            connection.execute(
                """INSERT INTO mcp_servers(
                    id,integration_id,name,transport,url,command,args_json,cwd,env_json,
                    auth_type,executable_approved,created_at,updated_at
                ) VALUES(?,?,?,?,?,?,?,?,?,?,?,?,?)""",
                (
                    server_id,
                    integration_id,
                    name,
                    transport,
                    url,
                    command,
                    _json(args),
                    str(payload.get("cwd") or "") or None,
                    _json(env),
                    auth_type,
                    int(approved),
                    now,
                    now,
                ),
            )

        await self.db.run(operation)
        return (await self.get_server(server_id)) or {}

    async def update_server(self, server_id: str, payload: dict[str, Any]) -> dict[str, Any]:
        current = await self.get_server(server_id)
        if not current:
            raise KeyError("MCP server not found")
        await self.disconnect(server_id)
        transport = str(payload.get("transport", current["transport"])).replace(
            "streamable-http", "streamable_http"
        )
        if transport not in {"stdio", "streamable_http"}:
            raise ValueError("MCP transport must be stdio or streamable_http")
        env = self._protect_env(server_id, dict(payload.get("env", current["env"])))
        bearer = payload.get("bearer_token")
        auth_type = str(payload.get("auth_type", current["auth_type"]))
        if bearer is not None:
            self.secrets.set(f"mcp.{server_id}.bearer_token", str(bearer))
            auth_type = "bearer" if bearer else "none"
        now = utcnow()
        await self.db.execute(
            """UPDATE mcp_servers SET name=?,transport=?,url=?,command=?,args_json=?,cwd=?,
            env_json=?,auth_type=?,executable_approved=?,updated_at=? WHERE id=?""",
            (
                str(payload.get("name", current["name"])).strip(),
                transport,
                str(payload.get("url", current.get("url")) or "") or None,
                str(payload.get("command", current.get("command")) or "") or None,
                _json(payload.get("args", current["args"])),
                str(payload.get("cwd", current.get("cwd")) or "") or None,
                _json(env),
                auth_type,
                int(payload.get("executable_approved", current["executable_approved"])),
                now,
                server_id,
            ),
        )
        await self.db.execute(
            "UPDATE integrations SET name=?,auth_method=?,updated_at=? WHERE id=?",
            (
                str(payload.get("name", current["name"])).strip(),
                auth_type,
                now,
                current["integration_id"],
            ),
        )
        return (await self.get_server(server_id)) or {}

    async def approve_executable(self, server_id: str, approved: bool) -> dict[str, Any]:
        server = await self.get_server(server_id)
        if not server:
            raise KeyError("MCP server not found")
        await self.db.execute(
            "UPDATE mcp_servers SET executable_approved=?,updated_at=? WHERE id=?",
            (int(approved), utcnow(), server_id),
        )
        if not approved:
            await self.disconnect(server_id)
        return (await self.get_server(server_id)) or {}

    async def set_enabled(self, server_id: str, enabled: bool) -> dict[str, Any]:
        server = await self.get_server(server_id)
        if not server:
            raise KeyError("MCP server not found")
        if enabled and server["transport"] == "stdio" and not server["executable_approved"]:
            raise PermissionError("Approve the local executable before enabling this server")
        await self.db.execute(
            "UPDATE integrations SET enabled=?,state=?,last_error=NULL,updated_at=? WHERE id=?",
            (
                int(enabled),
                "unavailable" if enabled else "disabled",
                utcnow(),
                server["integration_id"],
            ),
        )
        if enabled:
            await self.connect(server_id)
        else:
            await self.disconnect(server_id)
        return (await self.get_server(server_id)) or {}

    async def connect(self, server_id: str) -> dict[str, Any]:
        lock = self._locks.setdefault(server_id, asyncio.Lock())
        async with lock:
            server = await self.get_server(server_id)
            if not server:
                raise KeyError("MCP server not found")
            if not server["enabled"]:
                raise PermissionError("MCP server is disabled")
            if server_id in self.connections:
                connection = self.connections[server_id]
            else:
                connection = MCPConnection(server, self.secrets)
                self.connections[server_id] = connection
            await self._state(server["integration_id"], "connecting", None)
            try:
                await connection.open()
                discovery = await connection.discover()
                await self._store_discovery(server, discovery)
                await self._state(
                    server["integration_id"], "connected", None, connected=True
                )
                if self.on_tools_changed:
                    await self.on_tools_changed(server["integration_id"])
                return discovery
            except Exception as exc:
                await connection.close()
                self.connections.pop(server_id, None)
                await self._state(server["integration_id"], "error", str(exc))
                raise

    async def test_server(self, server_id: str) -> dict[str, Any]:
        server = await self.get_server(server_id)
        if not server:
            raise KeyError("MCP server not found")
        if server["transport"] == "stdio" and not server["executable_approved"]:
            raise PermissionError("Approve the local executable before testing it")
        temporary = server_id not in self.connections
        if not server["enabled"]:
            server["enabled"] = True
        started = time.perf_counter()
        connection = self.connections.get(server_id) or MCPConnection(server, self.secrets)
        try:
            await connection.open()
            discovery = await connection.discover()
            return {
                "ok": True,
                "protocol_version": discovery["protocol_version"],
                "tools": len(discovery["tools"]),
                "resources": len(discovery["resources"]),
                "prompts": len(discovery["prompts"]),
                "duration_ms": int((time.perf_counter() - started) * 1000),
            }
        finally:
            if temporary:
                await connection.close()

    async def disconnect(self, server_id: str) -> None:
        connection = self.connections.pop(server_id, None)
        if connection:
            await connection.close()
        server = await self.get_server(server_id)
        if server and not server["enabled"]:
            await self._state(server["integration_id"], "disabled", None)

    async def restart(self, server_id: str) -> dict[str, Any]:
        await self.disconnect(server_id)
        return await self.connect(server_id)

    async def _state(
        self,
        integration_id: str,
        state: str,
        error: str | None,
        *,
        connected: bool = False,
    ) -> None:
        await self.db.execute(
            """UPDATE integrations SET state=?,last_error=?,last_connected_at=CASE WHEN ?
            THEN ? ELSE last_connected_at END,updated_at=? WHERE id=?""",
            (state, error, int(connected), utcnow(), utcnow(), integration_id),
        )

    async def _store_discovery(
        self, server: dict[str, Any], discovery: dict[str, Any]
    ) -> None:
        integration_id = server["integration_id"]
        now = utcnow()

        def operation(connection: Any) -> None:
            remote_names: list[str] = []
            for tool in discovery["tools"]:
                remote_name = str(tool["name"])
                remote_names.append(remote_name)
                annotations = tool.get("annotations") or {}
                input_schema = tool.get("inputSchema") or {"type": "object"}
                if len(_json(input_schema).encode("utf-8")) > 100_000:
                    raise ValueError(f"MCP tool schema is too large: {remote_name}")
                operation_type = (
                    "write"
                    if annotations.get("destructiveHint")
                    or annotations.get("readOnlyHint") is False
                    else "read"
                )
                identifier = namespaced_tool_id(server["id"], remote_name)
                connection.execute(
                    """INSERT INTO integration_tools(
                        id,integration_id,remote_name,display_name,description,
                        input_schema_json,output_schema_json,operation_type,enabled,
                        available,metadata_json,updated_at
                    ) VALUES(?,?,?,?,?,?,?,?,0,1,?,?)
                    ON CONFLICT(integration_id,remote_name) DO UPDATE SET
                        id=excluded.id,display_name=excluded.display_name,
                        description=excluded.description,input_schema_json=excluded.input_schema_json,
                        output_schema_json=excluded.output_schema_json,
                        operation_type=excluded.operation_type,available=1,
                        metadata_json=excluded.metadata_json,last_error=NULL,
                        updated_at=excluded.updated_at""",
                    (
                        identifier,
                        integration_id,
                        remote_name,
                        tool.get("title") or remote_name,
                        str(tool.get("description") or "")[:4000],
                        _json(input_schema),
                        _json(tool.get("outputSchema") or {}),
                        operation_type,
                        _json({"annotations": annotations, "untrusted": True}),
                        now,
                    ),
                )
            if remote_names:
                placeholders = ",".join("?" for _ in remote_names)
                connection.execute(
                    f"""UPDATE integration_tools SET available=0,updated_at=?
                    WHERE integration_id=? AND remote_name NOT IN ({placeholders})""",
                    (now, integration_id, *remote_names),
                )
            else:
                connection.execute(
                    "UPDATE integration_tools SET available=0,updated_at=? WHERE integration_id=?",
                    (now, integration_id),
                )
            for resource_type, values in (
                ("resource", discovery["resources"]),
                ("prompt", discovery["prompts"]),
            ):
                for item in values:
                    remote_id = str(item.get("uri") or item.get("name") or "")
                    if not remote_id:
                        continue
                    identifier = str(uuid.uuid5(uuid.NAMESPACE_URL, f"{integration_id}:{resource_type}:{remote_id}"))
                    connection.execute(
                        """INSERT INTO integration_resources(
                            id,integration_id,resource_type,remote_id,name,description,
                            metadata_json,updated_at
                        ) VALUES(?,?,?,?,?,?,?,?)
                        ON CONFLICT(integration_id,resource_type,remote_id) DO UPDATE SET
                            name=excluded.name,description=excluded.description,
                            metadata_json=excluded.metadata_json,updated_at=excluded.updated_at""",
                        (
                            identifier,
                            integration_id,
                            resource_type,
                            remote_id,
                            item.get("name") or remote_id,
                            item.get("description") or "",
                            _json(item),
                            now,
                        ),
                    )

        await self.db.run(operation)

    async def tools(self, integration_id: str | None = None) -> list[dict[str, Any]]:
        where = "WHERE t.integration_id=?" if integration_id else ""
        params = (integration_id,) if integration_id else ()
        rows = await self.db.fetch_all(
            f"""SELECT t.*,i.name AS integration_name,i.state AS integration_state
            FROM integration_tools t JOIN integrations i ON i.id=t.integration_id
            {where} ORDER BY i.name,t.display_name""",
            params,
        )
        result: list[dict[str, Any]] = []
        for row in rows:
            item = dict(row)
            for field in ("input_schema_json", "output_schema_json", "metadata_json"):
                item[field.removesuffix("_json")] = json.loads(item.pop(field) or "{}")
            item["enabled"] = bool(item["enabled"])
            item["available"] = bool(item["available"])
            result.append(item)
        return result

    async def set_tool_enabled(self, tool_id: str, enabled: bool) -> dict[str, Any]:
        changed = await self.db.execute(
            "UPDATE integration_tools SET enabled=?,updated_at=? WHERE id=?",
            (int(enabled), utcnow(), tool_id),
        )
        if not changed:
            raise KeyError("MCP tool not found")
        row = await self.db.fetch_one(
            "SELECT integration_id FROM integration_tools WHERE id=?", (tool_id,)
        )
        if row and self.on_tools_changed:
            await self.on_tools_changed(str(row["integration_id"]))
        return next(item for item in await self.tools() if item["id"] == tool_id)

    async def call_tool(
        self, integration_id: str, remote_name: str, arguments: dict[str, Any]
    ) -> dict[str, Any]:
        row = await self.db.fetch_one(
            """SELECT s.id,t.id AS tool_id,t.enabled,t.available,i.enabled AS integration_enabled
            FROM mcp_servers s JOIN integrations i ON i.id=s.integration_id
            JOIN integration_tools t ON t.integration_id=i.id
            WHERE i.id=? AND t.remote_name=?""",
            (integration_id, remote_name),
        )
        if not row:
            raise KeyError("MCP tool not found")
        if not row["integration_enabled"] or not row["enabled"] or not row["available"]:
            raise PermissionError("MCP tool is disabled or unavailable")
        server_id = str(row["id"])
        server = await self.get_server(server_id)
        if not server:
            raise KeyError("MCP server not found")
        connection = self.connections.get(server_id)
        if connection is None:
            await self.connect(server_id)
            connection = self.connections[server_id]
        timeout = float(server.get("timeout_seconds") or 60)
        try:
            raw = await connection.call_tool(remote_name, arguments, timeout)
        except Exception:
            await connection.close()
            self.connections.pop(server_id, None)
            # One reconnect is safe for discovery/read tools. Mutating tools are not
            # repeated because their remote idempotency contract is unknown.
            tool = await self.db.fetch_one(
                "SELECT operation_type FROM integration_tools WHERE id=?", (row["tool_id"],)
            )
            if tool and tool["operation_type"] == "read":
                await self.connect(server_id)
                raw = await self.connections[server_id].call_tool(
                    remote_name, arguments, timeout
                )
            else:
                raise
        return {
            "ok": not bool(raw.get("isError")),
            "source": "external_mcp",
            "trust": "untrusted",
            "server_id": server_id,
            "tool": remote_name,
            "result": raw,
        }

    async def resources(self, integration_id: str | None = None) -> list[dict[str, Any]]:
        sql = "SELECT * FROM integration_resources"
        params: tuple[Any, ...] = ()
        if integration_id:
            sql += " WHERE integration_id=?"
            params = (integration_id,)
        sql += " ORDER BY resource_type,name"
        rows = await self.db.fetch_all(sql, params)
        for row in rows:
            row["metadata"] = json.loads(row.pop("metadata_json") or "{}")
        return rows

    async def import_config(self, value: dict[str, Any]) -> list[dict[str, Any]]:
        servers = value.get("mcpServers")
        if not isinstance(servers, dict):
            raise ValueError("Compatible MCP JSON must contain an mcpServers object")
        imported: list[dict[str, Any]] = []
        for name, config in servers.items():
            if not isinstance(config, dict):
                continue
            payload = dict(config)
            payload["name"] = str(name)
            if payload.get("url"):
                payload["transport"] = "streamable_http"
            else:
                payload["transport"] = "stdio"
            payload["enabled"] = False
            payload["executable_approved"] = False
            imported.append(await self.add_server(payload, imported=True))
        return imported

    async def export_config(self) -> dict[str, Any]:
        result: dict[str, Any] = {"mcpServers": {}}
        for server in await self.list_servers():
            config: dict[str, Any]
            if server["transport"] == "stdio":
                config = {
                    "command": server["command"],
                    "args": server["args"],
                    "env": server["env"],
                }
                if server.get("cwd"):
                    config["cwd"] = server["cwd"]
            else:
                config = {"url": server["url"]}
                if server["auth_type"] != "none":
                    config["auth"] = {"type": server["auth_type"], "secret": "configured"}
            config["disabled"] = not server["enabled"]
            result["mcpServers"][server["name"]] = config
        return result

    async def remove_server(self, server_id: str) -> bool:
        server = await self.get_server(server_id)
        if not server:
            return False
        await self.disconnect(server_id)
        for value in (server.get("env") or {}).values():
            if isinstance(value, dict) and value.get("secret"):
                self.secrets.delete(str(value["secret"]))
        self.secrets.delete(f"mcp.{server_id}.bearer_token")
        return bool(
            await self.db.execute(
                "DELETE FROM integrations WHERE id=?", (server["integration_id"],)
            )
        )

    async def start(self) -> None:
        for server in await self.list_servers():
            if not server["enabled"]:
                continue
            try:
                await self.connect(server["id"])
            except Exception:
                # The server state and redacted error are persisted by connect().
                continue

    async def refresh_connected(self) -> int:
        changed = 0
        for server_id, connection in list(self.connections.items()):
            server = await self.get_server(server_id)
            if not server:
                continue
            previous_hash = connection.discovery_hash
            try:
                discovery = await connection.discover()
                if discovery["discovery_hash"] != previous_hash:
                    await self._store_discovery(server, discovery)
                    changed += 1
                    if self.on_tools_changed:
                        await self.on_tools_changed(server["integration_id"])
            except Exception as exc:
                await connection.close()
                self.connections.pop(server_id, None)
                await self._state(server["integration_id"], "unavailable", str(exc))
        return changed

    async def close(self) -> None:
        connections = list(self.connections.values())
        self.connections.clear()
        await asyncio.gather(*(value.close() for value in connections), return_exceptions=True)
