import os
from pathlib import Path

import aiosqlite

SCHEMA = """
CREATE TABLE IF NOT EXISTS channels(
    id INTEGER PRIMARY KEY,
    username TEXT,
    title TEXT
);
CREATE TABLE IF NOT EXISTS posts(
    channel_id INTEGER NOT NULL,
    msg_id INTEGER NOT NULL,
    date INTEGER NOT NULL,
    text TEXT NOT NULL DEFAULT '',
    views INTEGER NOT NULL DEFAULT 0,
    forwards INTEGER NOT NULL DEFAULT 0,
    reactions INTEGER NOT NULL DEFAULT 0,
    replies INTEGER NOT NULL DEFAULT 0,
    media TEXT,
    link TEXT,
    PRIMARY KEY(channel_id, msg_id)
);
CREATE INDEX IF NOT EXISTS idx_posts_date ON posts(date);
"""

UPSERT = """
INSERT INTO posts(channel_id, msg_id, date, text, views, forwards, reactions, replies, media, link)
VALUES(:channel_id, :msg_id, :date, :text, :views, :forwards, :reactions, :replies, :media, :link)
ON CONFLICT(channel_id, msg_id) DO UPDATE SET
    text=excluded.text, views=excluded.views, forwards=excluded.forwards,
    reactions=excluded.reactions, replies=excluded.replies, media=excluded.media
"""


class DB:
    def __init__(self, conn: aiosqlite.Connection):
        self.conn = conn

    @classmethod
    async def open(cls, path: str) -> "DB":
        os.makedirs(os.path.dirname(path) or ".", exist_ok=True)
        conn = await aiosqlite.connect(path)
        conn.row_factory = aiosqlite.Row
        await conn.executescript(SCHEMA)
        await conn.commit()
        return cls(conn)

    @classmethod
    async def open_readonly(cls, path: str) -> "DB":
        """Только чтение: для MCP-сервера, схему и данные не меняет."""
        uri = Path(path).resolve().as_uri() + "?mode=ro"
        conn = await aiosqlite.connect(uri, uri=True, timeout=15)
        conn.row_factory = aiosqlite.Row
        return cls(conn)

    async def close(self):
        await self.conn.close()

    async def commit(self):
        await self.conn.commit()

    async def upsert_channel(self, cid: int, username: str | None, title: str):
        await self.conn.execute(
            "INSERT INTO channels(id, username, title) VALUES(?,?,?) "
            "ON CONFLICT(id) DO UPDATE SET username=excluded.username, title=excluded.title",
            (cid, username, title),
        )
        await self.conn.commit()

    async def upsert_post(self, row: dict):
        await self.conn.execute(UPSERT, row)

    async def delete_post(self, cid: int, msg_id: int):
        await self.conn.execute(
            "DELETE FROM posts WHERE channel_id=? AND msg_id=?", (cid, msg_id)
        )

    async def max_msg_id(self, cid: int) -> int:
        cur = await self.conn.execute(
            "SELECT COALESCE(MAX(msg_id), 0) FROM posts WHERE channel_id=?", (cid,)
        )
        return (await cur.fetchone())[0]

    async def recent_ids(self, cid: int, since_ts: int) -> list[int]:
        cur = await self.conn.execute(
            "SELECT msg_id FROM posts WHERE channel_id=? AND date>=? ORDER BY msg_id",
            (cid, since_ts),
        )
        return [r[0] for r in await cur.fetchall()]

    async def channels(self) -> list[dict]:
        cur = await self.conn.execute(
            "SELECT c.id, c.username, c.title, COUNT(p.msg_id) AS n, MAX(p.date) AS last "
            "FROM channels c LEFT JOIN posts p ON p.channel_id=c.id "
            "GROUP BY c.id ORDER BY c.title"
        )
        return [dict(r) for r in await cur.fetchall()]

    async def get_posts(
        self, start_ts: int, end_ts: int, channel_ids: list[int] | None = None
    ) -> list[dict]:
        sql = (
            "SELECT p.*, c.title AS channel_title FROM posts p "
            "JOIN channels c ON c.id=p.channel_id "
            "WHERE p.date>=? AND p.date<? AND p.text!=''"
        )
        args: list = [start_ts, end_ts]
        if channel_ids:
            sql += f" AND p.channel_id IN ({','.join('?' * len(channel_ids))})"
            args += channel_ids
        sql += " ORDER BY p.date"
        cur = await self.conn.execute(sql, args)
        return [dict(r) for r in await cur.fetchall()]
