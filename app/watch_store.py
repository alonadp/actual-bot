"""Таблицы watch_*: список чужих каналов и отпечатки их постов.

Живут в той же базе, но отдельно от channels и posts, поэтому в сводки, идеи
и стиль /post чужие посты не попадают. Тексты чужих постов здесь не хранятся.
"""

import time

SCHEMA = [
    """CREATE TABLE IF NOT EXISTS watch_channels(
        id INTEGER PRIMARY KEY,
        ref TEXT NOT NULL UNIQUE,
        tg_id INTEGER UNIQUE,
        access_hash INTEGER,
        username TEXT,
        title TEXT,
        status TEXT NOT NULL DEFAULT 'new',
        joined INTEGER NOT NULL DEFAULT 0,
        last_id INTEGER NOT NULL DEFAULT 0,
        error TEXT,
        retry_at INTEGER NOT NULL DEFAULT 0,
        polled_at INTEGER NOT NULL DEFAULT 0,
        added_at INTEGER NOT NULL
    )""",
    """CREATE TABLE IF NOT EXISTS watch_posts(
        channel_id INTEGER NOT NULL,
        msg_id INTEGER NOT NULL,
        date INTEGER NOT NULL,
        seen_at INTEGER,
        terms BLOB NOT NULL,
        links TEXT NOT NULL DEFAULT '',
        PRIMARY KEY(channel_id, msg_id)
    )""",
    "CREATE INDEX IF NOT EXISTS idx_watch_posts_date ON watch_posts(date)",
    "CREATE TABLE IF NOT EXISTS watch_meta(key TEXT PRIMARY KEY, value TEXT NOT NULL)",
]
# status: new — ещё не открыт; poll — читается опросом, ждёт подписки; live — подписан;
#         wait — заявка в закрытый канал отправлена; bad — не открылся, причина в error
# joined: 0 — нет; 1 — подписал бот; 2 — аккаунт был подписан раньше

READABLE = "status IN ('poll','live')"


class WatchStore:
    def __init__(self, conn):
        self.conn = conn  # общее соединение бота: второй писатель ловил бы «database is locked»

    async def init(self):
        for sql in SCHEMA:
            await self.conn.execute(sql)
        await self.conn.commit()

    async def _all(self, sql: str, *args) -> list[dict]:
        cur = await self.conn.execute(sql, args)
        return [dict(r) for r in await cur.fetchall()]

    async def _one(self, sql: str, *args) -> dict | None:
        rows = await self._all(sql, *args)
        return rows[0] if rows else None

    async def _run(self, sql: str, *args) -> int:
        cur = await self.conn.execute(sql, args)
        await self.conn.commit()
        return cur.rowcount

    # ---------- каналы ----------

    async def channels(self) -> list[dict]:
        return await self._all(
            "SELECT c.*, (SELECT COUNT(*) FROM watch_posts p WHERE p.channel_id=c.tg_id) AS n, "
            "(SELECT MAX(date) FROM watch_posts p WHERE p.channel_id=c.tg_id) AS last "
            "FROM watch_channels c ORDER BY c.id"
        )

    async def readable(self) -> list[dict]:
        return await self._all(f"SELECT * FROM watch_channels WHERE {READABLE} ORDER BY id")

    async def add(self, ref: str) -> bool:
        return await self._run(
            "INSERT OR IGNORE INTO watch_channels(ref, added_at) VALUES(?,?)", ref, int(time.time())
        ) > 0

    async def find(self, ref: str) -> dict | None:
        if ref.startswith("#"):
            return await self._one("SELECT * FROM watch_channels WHERE id=?", int(ref[1:]))
        return await self._one(
            "SELECT * FROM watch_channels WHERE ref=? OR lower(username)=?", ref, ref
        )

    async def by_tg_id(self, tg_id: int) -> dict | None:
        return await self._one("SELECT * FROM watch_channels WHERE tg_id=?", tg_id)

    async def update(self, cid: int, **fields):
        cols = ", ".join(f"{k}=?" for k in fields)
        await self._run(f"UPDATE watch_channels SET {cols} WHERE id=?", *fields.values(), cid)

    async def remove(self, ch: dict):
        if ch["tg_id"]:
            await self._run("DELETE FROM watch_posts WHERE channel_id=?", ch["tg_id"])
        await self._run("DELETE FROM watch_channels WHERE id=?", ch["id"])

    async def next_new(self, now: int) -> dict | None:
        return await self._one(
            "SELECT * FROM watch_channels WHERE status IN ('new','wait','bad') AND retry_at<=? "
            "ORDER BY status='new' DESC, retry_at, id LIMIT 1", now
        )

    async def next_join(self) -> dict | None:
        return await self._one(
            "SELECT * FROM watch_channels WHERE status='poll' AND retry_at<=? ORDER BY id LIMIT 1",
            int(time.time()),
        )

    async def next_poll(self, now: int, poll_sec: int, live_sec: int) -> dict | None:
        return await self._one(
            "SELECT * FROM watch_channels WHERE (status='poll' AND polled_at<=?) "
            "OR (status='live' AND polled_at<=?) ORDER BY polled_at LIMIT 1",
            now - poll_sec, now - live_sec,
        )

    async def forget_account(self):
        """Другой аккаунт: ключи доступа и подписки прежнего ему не подходят."""
        await self._run(
            "UPDATE watch_channels SET access_hash=NULL, joined=0, status='new', error=NULL, retry_at=0"
        )

    # ---------- посты ----------

    async def put_posts(self, rows: list[tuple]):
        """rows: (channel_id, msg_id, date, seen_at, terms, links). Правка поста обновляет отпечаток."""
        if rows:
            await self.conn.executemany(
                "INSERT INTO watch_posts(channel_id, msg_id, date, seen_at, terms, links) "
                "VALUES(?,?,?,?,?,?) ON CONFLICT(channel_id, msg_id) DO UPDATE SET "
                "terms=excluded.terms, links=excluded.links", rows,
            )
            await self.conn.commit()

    async def posts(self) -> list[dict]:
        return await self._all(
            "SELECT p.channel_id, p.msg_id, p.date, p.terms, p.links FROM watch_posts p "
            "JOIN watch_channels c ON c.tg_id=p.channel_id"
        )

    async def delete_posts(self, channel_id: int, ids: list[int]):
        for i in ids:
            await self.conn.execute(
                "DELETE FROM watch_posts WHERE channel_id=? AND msg_id=?", (channel_id, i))
        await self.conn.commit()

    async def cleanup(self, older_than: int):
        await self._run("DELETE FROM watch_posts WHERE date<?", older_than)

    async def stats(self, since: int) -> dict:
        r = await self._one("SELECT COUNT(*) AS n, MIN(date) AS first FROM watch_posts")
        lags = await self._all(
            "SELECT seen_at-date AS lag FROM watch_posts WHERE seen_at IS NOT NULL AND date>=?", since)
        lags = sorted(max(0, x["lag"]) for x in lags)
        return r | {"lag": lags[len(lags) // 2] if lags else None, "fresh": len(lags)}

    # ---------- настройки ----------

    async def get(self, key: str, default: str = "") -> str:
        r = await self._one("SELECT value FROM watch_meta WHERE key=?", key)
        return r["value"] if r else default

    async def set(self, key: str, value):
        await self._run(
            "INSERT INTO watch_meta(key, value) VALUES(?,?) "
            "ON CONFLICT(key) DO UPDATE SET value=excluded.value", key, str(value))
