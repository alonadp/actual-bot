"""OAuth 2.1 для Claude: вместо пароля — подтверждение кнопкой в Telegram-боте.

Подключение возможно только 10 минут после команды /mcp_connect. Токены в базе
лежат хэшами.
"""

import hashlib
import html
import json
import secrets
import time
from urllib.parse import urlsplit

from mcp.server.auth.provider import (
    AccessToken, AuthorizationCode, AuthorizationParams, AuthorizeError, RefreshToken,
    RegistrationError, TokenError, construct_redirect_uri,
)
from mcp.shared.auth import OAuthClientInformationFull, OAuthToken
from starlette.requests import Request
from starlette.responses import HTMLResponse, RedirectResponse

from .mcp_store import Store

ACCESS_TTL = 3600
REFRESH_TTL = 90 * 86400
CALLBACKS = {
    "https://claude.ai/api/mcp/auth_callback",
    "https://claude.com/api/mcp/auth_callback",
}
CLOSED = "Подключение закрыто. Отправь боту /mcp_connect и повтори в течение 10 минут."


def _hash(value: str) -> str:
    return hashlib.sha256(value.encode()).hexdigest()


def redirect_allowed(uri: str) -> bool:
    if uri in CALLBACKS:
        return True
    p = urlsplit(uri)  # Claude Code: локальный адрес с любым портом
    return p.scheme == "http" and p.hostname in ("localhost", "127.0.0.1") and p.path == "/callback"


class Provider:
    def __init__(self, store: Store, public_url: str):
        self.store = store
        self.public_url = public_url.rstrip("/")

    async def get_client(self, client_id: str):
        row = await self.store.one("SELECT data FROM oauth_clients WHERE client_id=?", client_id)
        return OAuthClientInformationFull.model_validate_json(row["data"]) if row else None

    async def register_client(self, client_info):
        if not await self.store.pairing_open():
            raise RegistrationError("invalid_client_metadata", CLOSED)
        if not all(redirect_allowed(str(u)) for u in client_info.redirect_uris or []):
            raise RegistrationError("invalid_redirect_uri", "Разрешены только адреса Claude")
        count = await self.store.one("SELECT COUNT(*) AS n FROM oauth_clients")
        if count["n"] >= 30:
            raise RegistrationError("invalid_client_metadata", "Лимит клиентов: /mcp_revoke в боте")
        await self.store.run(
            "INSERT INTO oauth_clients(client_id, data, created_at) VALUES(?,?,?)",
            client_info.client_id, client_info.model_dump_json(), int(time.time()))

    async def authorize(self, client, params: AuthorizationParams) -> str:
        if not await self.store.pairing_open():
            raise AuthorizeError("access_denied", CLOSED)
        if not redirect_allowed(str(params.redirect_uri)):
            raise AuthorizeError("invalid_request", "Недопустимый redirect_uri")
        count = await self.store.one(
            "SELECT COUNT(*) AS n FROM oauth_requests WHERE expires_at>?", int(time.time()))
        if count["n"] >= 5:
            raise AuthorizeError("temporarily_unavailable", "Слишком много запросов на вход")
        rid = secrets.token_urlsafe(32)
        await self.store.run(
            "INSERT INTO oauth_requests(nonce, rid_hash, client_id, params, user_code, expires_at) "
            "VALUES(?,?,?,?,?,?)",
            secrets.token_hex(8), _hash(rid), client.client_id, params.model_dump_json(),
            f"{secrets.randbelow(10**6):06d}", int(time.time()) + 600)
        return f"{self.public_url}/consent?rid={rid}"

    async def consent_page(self, request: Request):
        rid = request.query_params.get("rid", "")[:100]
        row = await self.store.one(
            "SELECT * FROM oauth_requests WHERE rid_hash=? AND expires_at>?",
            _hash(rid), int(time.time()))
        headers = {
            "Cache-Control": "no-store", "Referrer-Policy": "no-referrer",
            "X-Frame-Options": "DENY", "Content-Security-Policy": "default-src 'none'",
        }

        def page(body: str, refresh: bool = False, status: int = 200):
            meta = '<meta http-equiv="refresh" content="3">' if refresh else ""
            return HTMLResponse(
                f'<!doctype html><meta charset="utf-8">{meta}'
                f'<meta name="viewport" content="width=device-width">{body}',
                status_code=status, headers=headers)

        if not row or row["status"] == "done":
            return page("<p>Запрос устарел. Начни подключение заново.</p>", status=400)
        if row["status"] in ("new", "sent"):
            return page(
                "<h2>Подтверди вход в боте</h2><p>Код: <b>"
                f"{html.escape(row['user_code'])}</b></p>"
                "<p>Бот пришлёт сообщение с этим же кодом. Страница обновится сама.</p>",
                refresh=True)

        params = AuthorizationParams.model_validate_json(row["params"])
        if not await self.store.run(
            "UPDATE oauth_requests SET status='done' WHERE nonce=? AND status=?",
            row["nonce"], row["status"],
        ):
            return page("<p>Уже обработано.</p>", status=400)
        uri = str(params.redirect_uri)
        if row["status"] != "approved":
            return RedirectResponse(
                construct_redirect_uri(uri, error="access_denied", state=params.state), 302, headers)
        code = secrets.token_urlsafe(32)
        data = AuthorizationCode(
            code="", scopes=row["scopes"].split(), expires_at=time.time() + 300,
            client_id=row["client_id"], code_challenge=params.code_challenge,
            redirect_uri=params.redirect_uri,
            redirect_uri_provided_explicitly=params.redirect_uri_provided_explicitly,
            resource=params.resource, subject="owner")
        await self._save(code, "code", row["client_id"], secrets.token_hex(8), data, data.expires_at)
        return RedirectResponse(
            construct_redirect_uri(uri, code=code, state=params.state), 302, headers)

    # ---------- коды и токены ----------

    async def _save(self, token, kind, client_id, grant, model, expires):
        await self.store.run(
            "INSERT INTO oauth_tokens(hash, kind, client_id, grant_id, data, expires_at) "
            "VALUES(?,?,?,?,?,?)",
            _hash(token), kind, client_id, grant,
            model.model_dump_json(exclude={"code", "token"}), int(expires))

    async def _load(self, token, kind):
        return await self.store.one(
            "SELECT * FROM oauth_tokens WHERE hash=? AND kind=? AND expires_at>?",
            _hash(token), kind, int(time.time()))

    async def load_authorization_code(self, client, authorization_code: str):
        row = await self._load(authorization_code, "code")
        if not row or row["client_id"] != client.client_id:
            return None
        return AuthorizationCode(code=authorization_code, **json.loads(row["data"]))

    async def _issue(self, client_id, grant, scopes, resource) -> OAuthToken:
        now = int(time.time())
        access, refresh = secrets.token_urlsafe(32), secrets.token_urlsafe(32)
        await self._save(access, "access", client_id, grant, AccessToken(
            token="", client_id=client_id, scopes=scopes, expires_at=now + ACCESS_TTL,
            resource=resource, subject="owner"), now + ACCESS_TTL)
        await self._save(refresh, "refresh", client_id, grant, RefreshToken(
            token="", client_id=client_id, scopes=scopes, expires_at=now + REFRESH_TTL,
            resource=resource, subject="owner"), now + REFRESH_TTL)
        return OAuthToken(access_token=access, token_type="Bearer", expires_in=ACCESS_TTL,
                          scope=" ".join(scopes), refresh_token=refresh)

    async def exchange_authorization_code(self, client, authorization_code):
        row = await self._load(authorization_code.code, "code")
        if not row or not await self.store.run(
            "DELETE FROM oauth_tokens WHERE hash=?", row["hash"]
        ):
            raise TokenError("invalid_grant", "Код уже использован")
        return await self._issue(client.client_id, row["grant_id"],
                                 authorization_code.scopes, authorization_code.resource)

    async def load_refresh_token(self, client, refresh_token: str):
        row = await self._load(refresh_token, "refresh")
        if not row or row["client_id"] != client.client_id:
            return None
        return RefreshToken(token=refresh_token, **json.loads(row["data"]))

    async def exchange_refresh_token(self, client, refresh_token, scopes):
        row = await self._load(refresh_token.token, "refresh")
        if not row or not await self.store.run(
            "DELETE FROM oauth_tokens WHERE hash=?", row["hash"]
        ):
            raise TokenError("invalid_grant", "Токен уже использован")
        await self.store.run("DELETE FROM oauth_tokens WHERE grant_id=?", row["grant_id"])
        granted = [s for s in scopes if s in refresh_token.scopes] or refresh_token.scopes
        return await self._issue(client.client_id, row["grant_id"], granted, refresh_token.resource)

    async def load_access_token(self, token: str):
        row = await self._load(token, "access")
        return AccessToken(token=token, **json.loads(row["data"])) if row else None

    async def revoke_token(self, token):
        row = await self.store.one("SELECT grant_id FROM oauth_tokens WHERE hash=?", _hash(token.token))
        if row:
            await self.store.run("DELETE FROM oauth_tokens WHERE grant_id=?", row["grant_id"])
