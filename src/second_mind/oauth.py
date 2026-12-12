from __future__ import annotations

import asyncio
import base64
import hashlib
import json
import secrets
from dataclasses import dataclass, field
from datetime import UTC, datetime, timedelta
from typing import Any
from urllib.parse import parse_qs, urlencode, urlsplit

import httpx

from .config import SecretStore
from .db import Database

GOOGLE_AUTHORIZATION_ENDPOINT = "https://accounts.google.com/o/oauth2/v2/auth"
GOOGLE_TOKEN_ENDPOINT = "https://oauth2.googleapis.com/token"
GOOGLE_REVOCATION_ENDPOINT = "https://oauth2.googleapis.com/revoke"


def _utcnow() -> datetime:
    return datetime.now(UTC)


def _iso(value: datetime | None) -> str | None:
    return value.isoformat() if value else None


@dataclass(slots=True)
class OAuthSession:
    id: str
    integration_id: str
    client_id: str
    scopes: tuple[str, ...]
    state: str
    verifier: str
    redirect_uri: str
    server: asyncio.AbstractServer
    expires_at: datetime
    status: str = "waiting"
    error: str | None = None
    task: asyncio.Task[None] | None = field(default=None, repr=False)


class OAuthManager:
    """Installed-app OAuth with loopback callbacks and Credential Manager storage.

    SQLite contains only non-secret client metadata and authorization state. Access
    tokens, refresh tokens and client secrets are always delegated to SecretStore.
    """

    def __init__(
        self,
        db: Database,
        secrets_store: SecretStore,
        *,
        http_client_factory: Any | None = None,
        authorization_endpoint: str = GOOGLE_AUTHORIZATION_ENDPOINT,
        token_endpoint: str = GOOGLE_TOKEN_ENDPOINT,
        revocation_endpoint: str = GOOGLE_REVOCATION_ENDPOINT,
    ) -> None:
        self.db = db
        self.secrets = secrets_store
        self.http_client_factory = http_client_factory or httpx.AsyncClient
        self.authorization_endpoint = authorization_endpoint
        self.token_endpoint = token_endpoint
        self.revocation_endpoint = revocation_endpoint
        self.sessions: dict[str, OAuthSession] = {}
        self._lock = asyncio.Lock()

    @staticmethod
    def _secret_name(integration_id: str, kind: str) -> str:
        return f"oauth.{integration_id}.{kind}"

    async def configure_client(
        self,
        integration_id: str,
        client_id: str,
        client_secret: str | None,
        scopes: list[str],
    ) -> dict[str, Any]:
        client_id = client_id.strip()
        if not client_id:
            raise ValueError("OAuth Client ID is required")
        cleaned_scopes = sorted({scope.strip() for scope in scopes if scope.strip()})
        if not cleaned_scopes:
            raise ValueError("At least one OAuth scope is required")
        existing = await self.db.fetch_one(
            "SELECT client_id,scopes_json,status FROM oauth_clients WHERE integration_id=?",
            (integration_id,),
        )
        authorization_changed = bool(
            existing
            and (
                str(existing["client_id"]) != client_id
                or sorted(json.loads(existing["scopes_json"] or "[]")) != cleaned_scopes
            )
        )
        if authorization_changed:
            self._delete_tokens(integration_id)
        if client_secret is not None:
            self.secrets.set(
                self._secret_name(integration_id, "client_secret"), client_secret.strip()
            )
        now = _iso(_utcnow())
        await self.db.execute(
            """INSERT INTO oauth_clients(
                integration_id,provider,client_id,scopes_json,status,created_at,updated_at
            ) VALUES(?,?,?,?,?,?,?)
            ON CONFLICT(integration_id) DO UPDATE SET
                provider=excluded.provider,
                client_id=excluded.client_id,
                scopes_json=excluded.scopes_json,
                status=excluded.status,
                last_error=NULL,
                updated_at=excluded.updated_at""",
            (
                integration_id,
                "google",
                client_id,
                json.dumps(cleaned_scopes, ensure_ascii=False),
                (
                    "configured"
                    if authorization_changed or not existing
                    else str(existing["status"])
                ),
                now,
                now,
            ),
        )
        return await self.status(integration_id)

    async def start_google_authorization(self, integration_id: str) -> dict[str, Any]:
        row = await self.db.fetch_one(
            "SELECT client_id,scopes_json FROM oauth_clients WHERE integration_id=?",
            (integration_id,),
        )
        if not row:
            raise ValueError("Configure a Google Desktop OAuth Client ID first")
        client_id = str(row["client_id"])
        scopes = tuple(json.loads(row["scopes_json"]))
        verifier = secrets.token_urlsafe(64)[:96]
        challenge = base64.urlsafe_b64encode(
            hashlib.sha256(verifier.encode("ascii")).digest()
        ).rstrip(b"=").decode("ascii")
        state = secrets.token_urlsafe(32)
        session_id = secrets.token_urlsafe(24)

        session_ref: dict[str, OAuthSession] = {}

        async def callback(
            reader: asyncio.StreamReader, writer: asyncio.StreamWriter
        ) -> None:
            session = session_ref["value"]
            try:
                line = await asyncio.wait_for(reader.readline(), timeout=10)
                request_line = line.decode("ascii", errors="replace").strip()
                parts = request_line.split(" ")
                if len(parts) != 3 or parts[0] != "GET":
                    raise ValueError("Invalid OAuth callback request")
                while True:
                    header = await asyncio.wait_for(reader.readline(), timeout=10)
                    if header in {b"\r\n", b"\n", b""}:
                        break
                query = parse_qs(urlsplit(parts[1]).query)
                if query.get("state", [None])[0] != session.state:
                    raise ValueError("OAuth state validation failed")
                oauth_error = query.get("error", [None])[0]
                if oauth_error:
                    description = query.get("error_description", [oauth_error])[0]
                    raise ValueError(f"Google authorization failed: {description}")
                code = query.get("code", [None])[0]
                if not code:
                    raise ValueError("OAuth callback did not contain an authorization code")
                await self._exchange_code(session, code)
                session.status = "authorized"
                body = (
                    "<html><meta charset='utf-8'><body style='font-family:Segoe UI'>"
                    "<h2>Second Mind подключён к Google Calendar</h2>"
                    "<p>Можно закрыть эту вкладку и вернуться в приложение.</p></body></html>"
                )
                await self._write_response(writer, 200, "OK", body)
            except Exception as exc:
                session.status = "error"
                session.error = str(exc)
                await self._set_status(integration_id, "error", str(exc))
                body = (
                    "<html><meta charset='utf-8'><body style='font-family:Segoe UI'>"
                    "<h2>Не удалось завершить авторизацию</h2>"
                    "<p>Вернитесь в Second Mind и повторите попытку.</p></body></html>"
                )
                await self._write_response(writer, 400, "Bad Request", body)
            finally:
                session.server.close()
                await session.server.wait_closed()

        server = await asyncio.start_server(callback, "127.0.0.1", 0, limit=16_384)
        port = int(server.sockets[0].getsockname()[1])
        redirect_uri = f"http://127.0.0.1:{port}/oauth/callback"
        session = OAuthSession(
            id=session_id,
            integration_id=integration_id,
            client_id=client_id,
            scopes=scopes,
            state=state,
            verifier=verifier,
            redirect_uri=redirect_uri,
            server=server,
            expires_at=_utcnow() + timedelta(minutes=10),
        )
        session_ref["value"] = session
        async with self._lock:
            for old in list(self.sessions.values()):
                if old.integration_id == integration_id and old.status == "waiting":
                    old.status = "cancelled"
                    old.server.close()
            self.sessions[session_id] = session
        session.task = asyncio.create_task(
            self._expire_session(session), name=f"oauth-loopback-{integration_id}"
        )
        await self._set_status(integration_id, "authorizing", None)
        authorization_parameters = {
            "client_id": client_id,
            "redirect_uri": redirect_uri,
            "response_type": "code",
            "scope": " ".join(scopes),
            "access_type": "offline",
            "include_granted_scopes": "true",
            "prompt": "consent",
            "state": state,
            "code_challenge": challenge,
            "code_challenge_method": "S256",
        }
        authorization_url = (
            f"{self.authorization_endpoint}?{urlencode(authorization_parameters)}"
        )
        return {
            "session_id": session_id,
            "authorization_url": authorization_url,
            "redirect_uri": redirect_uri,
            "expires_at": _iso(session.expires_at),
        }

    async def _expire_session(self, session: OAuthSession) -> None:
        try:
            await asyncio.sleep(600)
            if session.status == "waiting":
                session.status = "expired"
                session.server.close()
                await session.server.wait_closed()
                await self._set_status(
                    session.integration_id, "configured", "Authorization timed out"
                )
        except asyncio.CancelledError:
            raise

    @staticmethod
    async def _write_response(
        writer: asyncio.StreamWriter, status: int, reason: str, body: str
    ) -> None:
        encoded = body.encode("utf-8")
        headers = (
            f"HTTP/1.1 {status} {reason}\r\n"
            "Content-Type: text/html; charset=utf-8\r\n"
            f"Content-Length: {len(encoded)}\r\n"
            "Cache-Control: no-store\r\n"
            "Connection: close\r\n\r\n"
        ).encode("ascii")
        writer.write(headers + encoded)
        await writer.drain()
        writer.close()
        await writer.wait_closed()

    async def _exchange_code(self, session: OAuthSession, code: str) -> None:
        payload: dict[str, str] = {
            "client_id": session.client_id,
            "code": code,
            "code_verifier": session.verifier,
            "grant_type": "authorization_code",
            "redirect_uri": session.redirect_uri,
        }
        client_secret = self.secrets.get(
            self._secret_name(session.integration_id, "client_secret")
        )
        if client_secret:
            payload["client_secret"] = client_secret
        async with self.http_client_factory(timeout=30.0) as client:
            response = await client.post(self.token_endpoint, data=payload)
            response.raise_for_status()
            token = response.json()
        await self._store_token(session.integration_id, token)

    async def _store_token(self, integration_id: str, token: dict[str, Any]) -> None:
        access_token = str(token.get("access_token") or "")
        if not access_token:
            raise ValueError("OAuth token response did not contain an access token")
        self.secrets.set(self._secret_name(integration_id, "access_token"), access_token)
        refresh_token = str(token.get("refresh_token") or "")
        if refresh_token:
            self.secrets.set(
                self._secret_name(integration_id, "refresh_token"), refresh_token
            )
        expires_at = _utcnow() + timedelta(seconds=max(1, int(token.get("expires_in", 3600))))
        self.secrets.set(
            self._secret_name(integration_id, "expires_at"), expires_at.isoformat()
        )
        granted_scopes = str(token.get("scope") or "")
        if granted_scopes:
            self.secrets.set(
                self._secret_name(integration_id, "granted_scopes"), granted_scopes
            )
        await self.db.execute(
            """UPDATE oauth_clients SET status='authorized',expires_at=?,last_error=NULL,
            updated_at=? WHERE integration_id=?""",
            (_iso(expires_at), _iso(_utcnow()), integration_id),
        )

    async def get_access_token(self, integration_id: str) -> str:
        access = self.secrets.get(self._secret_name(integration_id, "access_token"))
        expiry_text = self.secrets.get(self._secret_name(integration_id, "expires_at"))
        expiry: datetime | None = None
        if expiry_text:
            try:
                expiry = datetime.fromisoformat(expiry_text)
            except ValueError:
                expiry = None
        if access and expiry and expiry > _utcnow() + timedelta(seconds=60):
            return access
        return await self.refresh(integration_id)

    async def refresh(self, integration_id: str) -> str:
        row = await self.db.fetch_one(
            "SELECT client_id FROM oauth_clients WHERE integration_id=?", (integration_id,)
        )
        refresh_token = self.secrets.get(
            self._secret_name(integration_id, "refresh_token")
        )
        if not row or not refresh_token:
            await self._set_status(integration_id, "authorization_required", None)
            raise PermissionError("Google authorization is required")
        payload = {
            "client_id": str(row["client_id"]),
            "refresh_token": refresh_token,
            "grant_type": "refresh_token",
        }
        client_secret = self.secrets.get(
            self._secret_name(integration_id, "client_secret")
        )
        if client_secret:
            payload["client_secret"] = client_secret
        try:
            async with self.http_client_factory(timeout=30.0) as client:
                response = await client.post(self.token_endpoint, data=payload)
                response.raise_for_status()
                token = response.json()
            await self._store_token(integration_id, token)
            access = self.secrets.get(self._secret_name(integration_id, "access_token"))
            if not access:
                raise PermissionError("OAuth access token is unavailable")
            return access
        except Exception as exc:
            await self._set_status(integration_id, "authorization_required", str(exc))
            raise PermissionError("Google authorization has expired") from exc

    async def revoke(self, integration_id: str) -> dict[str, Any]:
        token = self.secrets.get(self._secret_name(integration_id, "refresh_token")) or self.secrets.get(
            self._secret_name(integration_id, "access_token")
        )
        if token:
            try:
                async with self.http_client_factory(timeout=30.0) as client:
                    response = await client.post(
                        self.revocation_endpoint,
                        data={"token": token},
                        headers={"Content-Type": "application/x-www-form-urlencoded"},
                    )
                    if response.status_code not in {200, 400}:
                        response.raise_for_status()
            finally:
                self._delete_tokens(integration_id)
        else:
            self._delete_tokens(integration_id)
        await self._set_status(integration_id, "revoked", None)
        return await self.status(integration_id)

    def _delete_tokens(self, integration_id: str) -> None:
        for kind in ("access_token", "refresh_token", "expires_at", "granted_scopes"):
            self.secrets.delete(self._secret_name(integration_id, kind))

    async def _set_status(
        self, integration_id: str, status: str, error: str | None
    ) -> None:
        await self.db.execute(
            "UPDATE oauth_clients SET status=?,last_error=?,updated_at=? WHERE integration_id=?",
            (status, error, _iso(_utcnow()), integration_id),
        )

    async def status(self, integration_id: str) -> dict[str, Any]:
        row = await self.db.fetch_one(
            """SELECT integration_id,provider,client_id,scopes_json,status,expires_at,
            last_error,created_at,updated_at FROM oauth_clients WHERE integration_id=?""",
            (integration_id,),
        )
        if not row:
            return {
                "integration_id": integration_id,
                "configured": False,
                "authorized": False,
                "status": "not_configured",
            }
        result = dict(row)
        result["scopes"] = json.loads(result.pop("scopes_json"))
        result["configured"] = True
        result["authorized"] = bool(
            result["status"] == "authorized"
            and self.secrets.get(self._secret_name(integration_id, "refresh_token"))
        )
        result["client_secret_configured"] = bool(
            self.secrets.get(self._secret_name(integration_id, "client_secret"))
        )
        result["granted_scopes"] = (
            self.secrets.get(self._secret_name(integration_id, "granted_scopes")) or ""
        ).split()
        return result

    async def session_status(self, session_id: str) -> dict[str, Any]:
        session = self.sessions.get(session_id)
        if not session:
            raise KeyError("OAuth session not found")
        return {
            "session_id": session.id,
            "integration_id": session.integration_id,
            "status": session.status,
            "error": session.error,
            "expires_at": _iso(session.expires_at),
        }

    async def close(self) -> None:
        async with self._lock:
            sessions = list(self.sessions.values())
        for session in sessions:
            session.server.close()
            await session.server.wait_closed()
            if session.task and not session.task.done():
                session.task.cancel()
        await asyncio.gather(
            *(session.task for session in sessions if session.task),
            return_exceptions=True,
        )
