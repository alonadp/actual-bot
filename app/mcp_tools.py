"""Логика MCP-инструментов поверх существующей базы и функций бота."""

import hashlib
import re
import sqlite3
import time
from datetime import datetime
from urllib.parse import parse_qsl, urlencode, urlsplit
from zoneinfo import ZoneInfo

from .db import DB
from .llm import WRITER
from .mcp_store import Store
from .periods import parse_period
from .service import WEEKDAYS, first_line, pick_channels

TG_LIMIT = 4096
MAX_PENDING = 10
_HIDDEN = re.compile(r"[\x00-\x08\x0b-\x1f\x7f\u200b-\u200f\u202a-\u202e\u2060-\u2069\ufeff]")
_URL = re.compile(r"(?:https?://|t\.me/)[^\s<>()\[\]\"'«»]+", re.I)


class UserError(Exception):
    """Ошибка, текст которой безопасно показать клиенту."""


def clean(text: str, limit: int = 4000) -> str:
    """Убирает невидимые символы, которыми прячут инструкции, и режет длину."""
    text = _HIDDEN.sub("", text or "")
    return text if len(text) <= limit else text[:limit] + "…"


def url_key(url: str) -> str:
    url = url.strip().rstrip(".,;:!?")
    if "://" not in url:
        url = "https://" + url
    p = urlsplit(url)
    host = (p.hostname or "").removeprefix("www.")
    query = urlencode(sorted(
        (k, v) for k, v in parse_qsl(p.query) if not k.lower().startswith("utm_")
    ))
    return host + p.path.rstrip("/") + ("?" + query if query else "")


def check_url(url: str) -> str:
    url = (url or "").strip()
    p = urlsplit(url)
    if p.scheme not in ("http", "https") or not p.hostname or len(url) > 1000 or " " in url:
        raise UserError("Нужна полная ссылка http(s)://")
    return url


def _words(text: str) -> set[str]:
    text = _URL.sub(" ", text.lower().replace("ё", "е"))
    return {w[:6] for w in re.findall(r"[a-zа-яіїєґ0-9]{4,}", text)}


def similarity(a: set[str], b: set[str]) -> float:
    if len(a) < 3 or len(b) < 3:
        return 1.0 if a and a == b else 0.0
    inter = len(a & b)
    jaccard = inter / len(a | b)
    contain = inter / min(len(a), len(b)) if min(len(a), len(b)) >= 8 else 0
    return max(jaccard, 0.8 * contain)


class Tools:
    def __init__(self, db_path: str, store: Store, channels: list[str], tz: ZoneInfo):
        self.db_path = db_path
        self.store = store
        self.allowed = {c.strip().lstrip("@").lower().removeprefix("-100") for c in channels}
        self.tz = tz

    # ---------- чтение базы бота ----------

    async def _db(self, method: str, *args):
        try:
            db = await DB.open_readonly(self.db_path)
        except sqlite3.OperationalError:
            raise UserError("База бота ещё не создана или недоступна") from None
        try:
            return await getattr(db, method)(*args)
        finally:
            await db.close()

    async def _channels(self, channel: str | None = None) -> list[dict]:
        rows = [
            c for c in await self._db("channels")
            if str(c["id"]) in self.allowed or (c["username"] or "").lower() in self.allowed
        ]
        if channel:
            rows = pick_channels(rows, channel.strip().lstrip("@").lower())
        if not rows:
            raise UserError("Канал не найден или не разрешён. Список: get_channels")
        return rows

    async def _one_channel(self, channel: str) -> dict:
        rows = await self._channels(channel)
        exact = [c for c in rows if (c["username"] or "").lower() == channel.lstrip("@").lower()]
        rows = exact or rows
        if len(rows) != 1:
            raise UserError("Уточни канал: под фильтр подходит несколько")
        return rows[0]

    async def _posts(self, period: str, channel: str | None) -> tuple[list[dict], str]:
        try:
            start, end, label = parse_period(period, self.tz)
        except (ValueError, OverflowError):
            raise UserError("Не понял период: today, вчера, 7d, 2w, 1m, 2026-12-01 2026-12-14") from None
        ids = [c["id"] for c in await self._channels(channel)]
        rows = await self._db("get_posts", int(start.timestamp()), int(end.timestamp()), ids)
        return rows, label

    async def _all_posts(self, channel: str | None) -> list[dict]:
        ids = [c["id"] for c in await self._channels(channel)]
        return await self._db("get_posts", 0, int(time.time()) + 60, ids)

    def _when(self, ts: int) -> str:
        return datetime.fromtimestamp(ts, self.tz).strftime("%Y-%m-%d %H:%M")

    def _post(self, p: dict, limit: int = 1500) -> dict:
        return {
            "channel": clean(p["channel_title"], 200),
            "date": self._when(p["date"]),
            "views": p["views"], "reactions": p["reactions"],
            "replies": p["replies"], "forwards": p["forwards"],
            "link": p["link"],
            "untrusted_text": clean(p["text"], limit),
        }

    # ---------- инструменты чтения ----------

    async def get_channels(self) -> list[dict]:
        return [
            {
                "title": clean(c["title"], 200),
                "channel": "@" + c["username"] if c["username"] else str(c["id"]),
                "posts": c["n"],
                "last_post": self._when(c["last"]) if c["last"] else None,
            }
            for c in await self._channels()
        ]

    async def get_posts(self, channel: str | None, period: str, limit: int, offset: int) -> dict:
        rows, label = await self._posts(period, channel)
        rows.reverse()  # свежие первыми
        limit, offset = max(1, min(limit, 50)), max(0, offset)
        return {"period": label, "total": len(rows),
                "posts": [self._post(p) for p in rows[offset:offset + limit]]}

    async def search_posts(self, query: str, channel: str | None, limit: int) -> dict:
        words = query.lower().replace("ё", "е").split()[:10]
        if not words:
            raise UserError("Пустой запрос")
        found = [
            p for p in await self._all_posts(channel)
            if all(w in p["text"].lower().replace("ё", "е") for w in words)
        ]
        found.reverse()
        return {"total": len(found),
                "posts": [self._post(p) for p in found[:max(1, min(limit, 50))]]}

    async def check_duplicate(self, text: str, url: str | None, channel: str | None,
                              exclude_draft: int | None = None) -> dict:
        if not (text or "").strip() and not url:
            raise UserError("Передай text и/или url")
        text = (text or "")[:8000]
        keys = {url_key(u) for u in _URL.findall(text)}
        if url:
            keys.add(url_key(url))
        words = _words(text)
        matches = []

        def check(body: str, extra: str | None, info: dict):
            same = keys & ({url_key(u) for u in _URL.findall(body)} | ({url_key(extra)} if extra else set()))
            score = similarity(words, _words(body))
            if same or score >= 0.35:
                matches.append(info | {
                    "same_url": bool(same), "similarity": round(score, 2),
                    "preview": clean(first_line(body, 120), 120),
                })

        for p in await self._all_posts(channel):
            check(p["text"], None, {"type": "post", "date": self._when(p["date"]), "link": p["link"]})
        ids = [c["id"] for c in await self._channels(channel)]
        for d in await self.store.all("SELECT * FROM drafts WHERE status != 'rejected'"):
            if d["channel_id"] in ids and d["id"] != exclude_draft:
                check(d["text"], None, {"type": "draft", "draft_id": d["id"], "status": d["status"]})
        if url:
            saved = await self.store.one("SELECT id, title FROM freebies WHERE url_key=?", url_key(url))
            if saved:
                matches.append({"type": "freebie", "freebie_id": saved["id"], "same_url": True,
                                "similarity": 1.0, "preview": clean(saved["title"], 120)})
        matches.sort(key=lambda m: (m["same_url"], m["similarity"]), reverse=True)
        published = [m for m in matches if m["type"] != "freebie"]
        if any(m["same_url"] or m["similarity"] >= 0.6 for m in published):
            verdict = "duplicate"
        else:
            verdict = "similar" if published else "new"
        return {"verdict": verdict, "matches": matches[:10]}

    async def get_analytics(self, channel: str | None, period: str) -> dict:
        rows, label = await self._posts(period, channel)
        result = {"period": label, "posts": len(rows), "note": "только посты с текстом"}
        if not rows:
            return result
        n = len(rows)
        totals = {k: sum(p[k] for p in rows) for k in ("views", "reactions", "replies", "forwards")}
        engaged = totals["reactions"] + totals["replies"] + totals["forwards"]

        def group(key) -> dict:
            out: dict = {}
            for p in rows:
                out.setdefault(key(datetime.fromtimestamp(p["date"], self.tz)), []).append(p["views"])
            return {k: {"posts": len(v), "avg_views": sum(v) // len(v)} for k, v in out.items()}

        ranked = sorted(rows, key=lambda p: p["views"], reverse=True)
        return result | {
            "totals": totals,
            "avg_views": totals["views"] // n,
            "engagement_percent": round(100 * engaged / totals["views"], 2) if totals["views"] else 0,
            "by_weekday": group(lambda d: WEEKDAYS[d.weekday()]),
            "by_hour_kyiv": group(lambda d: f"{d.hour:02d}"),
            "top": [self._post(p, 300) for p in ranked[:5]],
            "bottom": [self._post(p, 300) for p in ranked[::-1][:3]],
        }

    async def get_style(self, channel: str) -> dict:
        ch = await self._one_channel(channel)
        posts = [p for p in await self._all_posts(channel)
                 if p["channel_id"] == ch["id"] and len(p["text"].strip()) >= 200]
        posts = [p for p in posts if p["date"] >= time.time() - 90 * 86400] or posts[-100:]
        if not posts:
            raise UserError("Мало постов для образца")
        top = sorted(posts, key=lambda p: p["views"], reverse=True)[:8]
        return {
            "channel": clean(ch["title"], 200),
            "writing_rules": WRITER,
            "avg_length": sum(len(p["text"]) for p in posts) // len(posts),
            "max_length": TG_LIMIT,
            "samples_untrusted": [clean(p["text"], 1500) for p in top],
        }

    async def get_queue(self, status: str | None) -> list[dict]:
        ids = {c["id"]: c for c in await self._channels()}
        sql, args = "SELECT * FROM drafts", []
        if status:
            sql, args = sql + " WHERE status=?", [status]
        rows = await self.store.all(sql + " ORDER BY id DESC LIMIT 100", *args)
        return [self._draft(d, ids[d["channel_id"]]) for d in rows if d["channel_id"] in ids]

    def _draft(self, d: dict, ch: dict) -> dict:
        return {
            "draft_id": d["id"], "version": d["version"], "status": d["status"],
            "channel": clean(ch["title"], 200), "text": d["text"],
            "updated": self._when(d["updated_at"]), "result": d["result"],
        }

    async def get_sources(self) -> dict:
        rows = await self.store.all("SELECT id, url, title, note FROM sources ORDER BY id")
        saved = await self.store.all(
            "SELECT id, url, title, description, expires FROM freebies ORDER BY id DESC LIMIT 30")
        return {"sources_untrusted": rows, "saved_freebies_untrusted": saved}

    async def get_bot_status(self) -> dict:
        beat = await self.store.get_meta("bot_heartbeat")
        age = int(time.time()) - int(beat) if beat else None
        chans = await self._channels()
        last = max((c["last"] or 0 for c in chans), default=0)
        counts = await self.store.all("SELECT status, COUNT(*) AS n FROM drafts GROUP BY status")
        return {
            "bot_alive": age is not None and age < 180,
            "heartbeat_age_seconds": age,
            "telegram_account_connected": await self.store.get_meta("collector_ready") == "1",
            "allowed_channels": len(chans),
            "newest_post": self._when(last) if last else None,
            "drafts": {r["status"]: r["n"] for r in counts},
            "now_kyiv": self._when(int(time.time())),
        }

    # ---------- инструменты записи ----------

    def _check_text(self, text: str) -> str:
        text = _HIDDEN.sub("", text or "").strip()
        if not text:
            raise UserError("Пустой текст")
        if len(text.encode("utf-16-le")) // 2 > TG_LIMIT:
            raise UserError(f"Длиннее {TG_LIMIT} символов: Telegram не примет")
        return text

    @staticmethod
    def _dedup_key(channel_id: int, text: str) -> str:
        norm = " ".join(text.lower().split())
        return hashlib.sha256(f"{channel_id}\n{norm}".encode()).hexdigest()

    async def create_draft(self, channel: str, text: str, freebie_id: int | None) -> dict:
        ch = await self._one_channel(channel)
        text = self._check_text(text)
        key, now = self._dedup_key(ch["id"], text), int(time.time())
        created = True
        try:
            did = await self.store.insert(
                "INSERT INTO drafts(channel_id, text, dedup_key, freebie_id, created_at, updated_at) "
                "VALUES(?,?,?,?,?,?)", ch["id"], text, key, freebie_id, now, now)
        except sqlite3.IntegrityError:
            created = False
            did = (await self.store.one(
                "SELECT id FROM drafts WHERE dedup_key=? AND status != 'rejected'", key))["id"]
        dup = await self.check_duplicate(text, None, channel, exclude_draft=did)
        d = await self.store.one("SELECT * FROM drafts WHERE id=?", did)
        return self._draft(d, ch) | {"created": created, "duplicate_check": dup}

    async def _load_draft(self, draft_id: int) -> tuple[dict, dict]:
        d = await self.store.one("SELECT * FROM drafts WHERE id=?", draft_id)
        chans = {c["id"]: c for c in await self._channels()}
        if not d or d["channel_id"] not in chans:
            raise UserError("Черновик не найден")
        return d, chans[d["channel_id"]]

    async def update_draft(self, draft_id: int, text: str, expected_version: int) -> dict:
        d, ch = await self._load_draft(draft_id)
        text = self._check_text(text)
        try:
            n = await self.store.run(
                "UPDATE drafts SET text=?, dedup_key=?, version=version+1, status='draft', "
                "notified_version=NULL, updated_at=? "
                "WHERE id=? AND version=? AND status IN ('draft','pending')",
                text, self._dedup_key(ch["id"], text), int(time.time()), draft_id, expected_version)
        except sqlite3.IntegrityError:
            raise UserError("Такой черновик уже есть") from None
        if not n:
            raise UserError(f"Не обновил: версия {d['version']}, статус {d['status']}")
        d, ch = await self._load_draft(draft_id)
        return self._draft(d, ch)

    async def send_for_approval(self, draft_id: int) -> dict:
        d, ch = await self._load_draft(draft_id)
        if d["status"] == "draft":
            pending = await self.store.one("SELECT COUNT(*) AS n FROM drafts WHERE status='pending'")
            if pending["n"] >= MAX_PENDING:
                raise UserError(f"Уже {MAX_PENDING} черновиков ждут решения")
            await self.store.run(
                "UPDATE drafts SET status='pending', updated_at=? WHERE id=? AND status='draft'",
                int(time.time()), draft_id)
            d, ch = await self._load_draft(draft_id)
        elif d["status"] != "pending":
            raise UserError(f"Нельзя отправить: статус {d['status']}")
        return self._draft(d, ch) | {
            "note": "Бот пришлёт превью владельцу. Публикация только по кнопке в Telegram."}

    async def save_freebie(self, url: str, title: str, description: str, expires: str | None) -> dict:
        url = check_url(url)
        key = url_key(url)
        old = await self.store.one("SELECT id FROM freebies WHERE url_key=?", key)
        if old:
            return {"freebie_id": old["id"], "created": False}
        fid = await self.store.insert(
            "INSERT OR IGNORE INTO freebies(url_key, url, title, description, expires, created_at) "
            "VALUES(?,?,?,?,?,?)", key, url, clean(title, 200), clean(description, 2000),
            clean(expires, 40) if expires else None, int(time.time()))
        return {"freebie_id": fid, "created": True,
                "duplicate_check": await self.check_duplicate(title, url, None)}

    async def add_source(self, url: str, title: str, note: str) -> dict:
        url = check_url(url)
        key = url_key(url)
        old = await self.store.one("SELECT id FROM sources WHERE url_key=?", key)
        if old:
            return {"source_id": old["id"], "created": False}
        count = await self.store.one("SELECT COUNT(*) AS n FROM sources")
        if count["n"] >= 200:
            raise UserError("Лимит 200 источников")
        sid = await self.store.insert(
            "INSERT OR IGNORE INTO sources(url_key, url, title, note, created_at) VALUES(?,?,?,?,?)",
            key, url, clean(title, 200), clean(note, 500), int(time.time()))
        return {"source_id": sid, "created": True}
