"""Общее хранилище бота и MCP-сервера: черновики, халява, источники, доступы.

Отдельный файл data/mcp/mcp.db: основную базу постов MCP открывает только на чтение.
Все переходы статусов — одним условным UPDATE, поэтому двойные нажатия безопасны.
"""

import os
import time

import aiosqlite

SCHEMA = """
CREATE TABLE IF NOT EXISTS meta(key TEXT PRIMARY KEY, value TEXT NOT NULL);
CREATE TABLE IF NOT EXISTS drafts(
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    channel_id INTEGER NOT NULL,
    text TEXT NOT NULL,
    status TEXT NOT NULL DEFAULT 'draft',
    version INTEGER NOT NULL DEFAULT 1,
    dedup_key TEXT NOT NULL,
    freebie_id INTEGER,
    created_at INTEGER NOT NULL,
    updated_at INTEGER NOT NULL,
    notified_version INTEGER,
    result TEXT
);
CREATE UNIQUE INDEX IF NOT EXISTS uq_drafts_dedup
    ON drafts(dedup_key) WHERE status != 'rejected';
CREATE TABLE IF NOT EXISTS freebies(
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    url_key TEXT NOT NULL UNIQUE,
    url TEXT NOT NULL,
    title TEXT NOT NULL,
    description TEXT NOT NULL DEFAULT '',
    expires TEXT,
    created_at INTEGER NOT NULL
);
CREATE TABLE IF NOT EXISTS sources(
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    url_key TEXT NOT NULL UNIQUE,
    url TEXT NOT NULL,
    title TEXT NOT NULL,
    note TEXT NOT NULL DEFAULT '',
    created_at INTEGER NOT NULL
);
CREATE TABLE IF NOT EXISTS audit(
    ts INTEGER NOT NULL, client_id TEXT, tool TEXT NOT NULL,
    ok INTEGER NOT NULL, ms INTEGER NOT NULL, info TEXT
);
CREATE TABLE IF NOT EXISTS oauth_clients(
    client_id TEXT PRIMARY KEY, data TEXT NOT NULL, created_at INTEGER NOT NULL
);
CREATE TABLE IF NOT EXISTS oauth_requests(
    nonce TEXT PRIMARY KEY, rid_hash TEXT NOT NULL UNIQUE, client_id TEXT NOT NULL,
    params TEXT NOT NULL, user_code TEXT NOT NULL, status TEXT NOT NULL DEFAULT 'new',
    scopes TEXT, expires_at INTEGER NOT NULL
);
CREATE TABLE IF NOT EXISTS oauth_tokens(
    hash TEXT PRIMARY KEY, kind TEXT NOT NULL, client_id TEXT NOT NULL,
    grant_id TEXT NOT NULL, data TEXT NOT NULL, expires_at INTEGER NOT NULL
);
"""


def store_path(db_path: str) -> str:
    return os.path.join(os.path.dirname(db_path) or ".", "mcp", "mcp.db")


class Store:
    def __init__(self, conn: aiosqlite.Connection):
        self.conn = conn

    @classmethod
    async def open(cls, path: str) -> "Store":
        os.makedirs(os.path.dirname(path) or ".", mode=0o700, exist_ok=True)
        conn = await aiosqlite.connect(path, isolation_level=None, timeout=15)
        conn.row_factory = aiosqlite.Row
        await conn.executescript(SCHEMA)
        os.chmod(path, 0o600)
        return cls(conn)

    async def close(self):
        await self.conn.close()

    async def run(self, sql: str, *args) -> int:
        """Возвращает число изменённых строк."""
        async with self.conn.execute(sql, args) as cur:
            return cur.rowcount

    async def insert(self, sql: str, *args) -> int:
        async with self.conn.execute(sql, args) as cur:
            return cur.lastrowid

    async def all(self, sql: str, *args) -> list[dict]:
        async with self.conn.execute(sql, args) as cur:
            return [dict(r) for r in await cur.fetchall()]

    async def one(self, sql: str, *args) -> dict | None:
        rows = await self.all(sql, *args)
        return rows[0] if rows else None

    async def get_meta(self, key: str) -> str | None:
        row = await self.one("SELECT value FROM meta WHERE key=?", key)
        return row["value"] if row else None

    async def set_meta(self, key: str, value: str):
        await self.run(
            "INSERT INTO meta(key, value) VALUES(?,?) "
            "ON CONFLICT(key) DO UPDATE SET value=excluded.value",
            key, value,
        )

    async def pairing_open(self) -> bool:
        return int(await self.get_meta("pairing_until") or 0) > time.time()

    async def revoke_all(self):
        for table in ("oauth_tokens", "oauth_requests", "oauth_clients"):
            await self.run(f"DELETE FROM {table}")
        await self.set_meta("pairing_until", "0")

    async def cleanup(self):
        now = int(time.time())
        await self.run("DELETE FROM oauth_tokens WHERE expires_at<?", now)
        await self.run("DELETE FROM oauth_requests WHERE expires_at<?", now)
        await self.run("DELETE FROM audit WHERE ts<?", now - 180 * 86400)
