import asyncio
import logging
import os
import re
import time

from telethon import TelegramClient, events, utils
from telethon.errors import SessionPasswordNeededError
from telethon.sessions import StringSession

log = logging.getLogger("collector")


def _norm(ref: str):
    ref = ref.strip().replace("https://t.me/", "").replace("t.me/", "").lstrip("@")
    return int(ref) if ref.lstrip("-").isdigit() else ref


def _media_label(m) -> str | None:
    if not m.media:
        return None
    if m.photo:
        return "photo"
    if m.video:
        return "video"
    if m.poll:
        return "poll"
    if m.document:
        return "file"
    return type(m.media).__name__


class Collector:
    def __init__(self, cfg, db):
        self.cfg = cfg
        self.db = db
        self.client = TelegramClient(
            StringSession(cfg.tg_session or self._read_session()),
            cfg.api_id,
            cfg.api_hash,
        )
        self.entities: dict[int, object] = {}
        self.ready = False
        self.failed: list[str] = []
        self._handlers_added = False
        self._phone: str | None = None
        self._code_hash: str | None = None
        self._lock = asyncio.Lock()

    # ---------- сессия и вход ----------

    def _read_session(self) -> str:
        try:
            with open(self.cfg.session_file) as f:
                return f.read().strip()
        except FileNotFoundError:
            return ""

    def _save_session(self):
        os.makedirs(os.path.dirname(self.cfg.session_file) or ".", exist_ok=True)
        with open(self.cfg.session_file, "w") as f:
            f.write(self.client.session.save())
        os.chmod(self.cfg.session_file, 0o600)

    async def start(self) -> bool:
        """True, если аккаунт уже подключён. Иначе нужен /login в боте."""
        await self.client.connect()
        if not await self.client.is_user_authorized():
            log.warning("Telegram-аккаунт не подключён: нужен /login в боте")
            return False
        await self._init_channels()
        return True

    async def login_send_code(self, phone: str):
        phone = "+" + re.sub(r"\D", "", phone)
        if not self.client.is_connected():
            await self.client.connect()
        sent = await self.client.send_code_request(phone)
        self._phone, self._code_hash = phone, sent.phone_code_hash

    async def login_code(self, code: str) -> bool:
        """True — вход завершён, False — нужен пароль 2FA."""
        code = re.sub(r"\D", "", code)
        try:
            await self.client.sign_in(self._phone, code, phone_code_hash=self._code_hash)
        except SessionPasswordNeededError:
            return False
        await self._finish_login()
        return True

    async def login_password(self, password: str):
        await self.client.sign_in(password=password)
        await self._finish_login()

    async def _finish_login(self):
        self._save_session()
        await self._init_channels()

    async def stop(self):
        await self.client.disconnect()

    # ---------- каналы ----------

    async def _init_channels(self):
        self.failed = []
        for ref in self.cfg.channels:
            try:
                ent = await self.client.get_entity(_norm(ref))
            except Exception as e:
                log.error("канал %s недоступен: %s", ref, e)
                self.failed.append(ref)
                continue
            self.entities[ent.id] = ent
            await self.db.upsert_channel(
                ent.id, getattr(ent, "username", None), getattr(ent, "title", str(ent.id))
            )
            log.info("канал: %s (%s)", getattr(ent, "title", ent.id), ent.id)
        if not self._handlers_added and self.entities:
            chats = list(self.entities.values())
            self.client.add_event_handler(self._on_msg, events.NewMessage(chats=chats))
            self.client.add_event_handler(self._on_msg, events.MessageEdited(chats=chats))
            self._handlers_added = True
        self.ready = True

    def _row(self, ent, m) -> dict:
        reactions = 0
        if m.reactions and m.reactions.results:
            reactions = sum(r.count for r in m.reactions.results)
        replies = m.replies.replies if m.replies else 0
        username = getattr(ent, "username", None)
        link = (
            f"https://t.me/{username}/{m.id}"
            if username
            else f"https://t.me/c/{ent.id}/{m.id}"
        )
        return dict(
            channel_id=ent.id,
            msg_id=m.id,
            date=int(m.date.timestamp()),
            text=m.message or "",
            views=m.views or 0,
            forwards=m.forwards or 0,
            reactions=reactions,
            replies=replies or 0,
            media=_media_label(m),
            link=link,
        )

    async def _on_msg(self, event):
        try:
            real_id, _ = utils.resolve_id(event.chat_id)
            ent = self.entities.get(real_id)
            m = event.message
            if ent is None or m.action is not None:
                return
            await self.db.upsert_post(self._row(ent, m))
            await self.db.commit()
        except Exception:
            log.exception("ошибка обработки нового поста")

    async def sync_channel(self, ent) -> int:
        n = 0
        last = await self.db.max_msg_id(ent.id)
        async for m in self.client.iter_messages(ent, min_id=last, reverse=True):
            if m.action is not None:
                continue
            await self.db.upsert_post(self._row(ent, m))
            n += 1
            if n % 200 == 0:
                await self.db.commit()
        await self.db.commit()
        return n

    async def sync_all(self) -> int:
        if not self.ready:
            return 0
        async with self._lock:
            total = 0
            for ent in self.entities.values():
                try:
                    total += await self.sync_channel(ent)
                except Exception:
                    log.exception("не удалось синкнуть %s", ent.id)
            return total

    async def refresh_recent(self, days: int = 7):
        """Обновляет просмотры/реакции у свежих постов, убирает удалённые."""
        if not self.ready:
            return
        async with self._lock:
            since = int(time.time()) - days * 86400
            for ent in self.entities.values():
                try:
                    ids = await self.db.recent_ids(ent.id, since)
                    for i in range(0, len(ids), 100):
                        chunk = ids[i : i + 100]
                        msgs = await self.client.get_messages(ent, ids=chunk)
                        for msg_id, m in zip(chunk, msgs):
                            if m is None or m.action is not None:
                                await self.db.delete_post(ent.id, msg_id)
                            else:
                                await self.db.upsert_post(self._row(ent, m))
                    await self.db.commit()
                except Exception:
                    log.exception("не удалось обновить %s", ent.id)
