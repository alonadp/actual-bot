"""Чтение чужих каналов отдельным Telegram-аккаунтом.

Подписанные каналы Telegram присылает сам, сразу после выхода поста. Пока подписки нет,
канал читается опросом раз в пару минут. Подписанные тоже перечитываются раз в 10 минут:
так закрываются пропуски после обрыва связи и перезапуска.

Все запросы к Telegram идут по одному, с паузой, из одного цикла: так меньше риск
ограничений. Аккаунт только читает и подписывается, ничего не пишет.
"""

import asyncio
import logging
import os
import random
import re
import time
from datetime import datetime

from telethon import TelegramClient, errors, events, utils
from telethon.errors import (
    AuthKeyError,
    ChannelInvalidError,
    ChannelPrivateError,
    ChannelsTooMuchError,
    FloodWaitError,
    InviteHashExpiredError,
    InviteHashInvalidError,
    InviteRequestSentError,
    RPCError,
    SessionPasswordNeededError,
    UnauthorizedError,
    UserAlreadyParticipantError,
    UsernameInvalidError,
)
from telethon.sessions import StringSession
from telethon.tl.functions.channels import JoinChannelRequest, LeaveChannelRequest
from telethon.tl.functions.messages import CheckChatInviteRequest, ImportChatInviteRequest
from telethon.tl.types import InputPeerChannel

from .watch_match import Match, Query, covers, find, fingerprint, search_words
from .watch_store import WatchStore

log = logging.getLogger("watch")

# Новые ошибки есть не во всех версиях Telethon, поэтому берём их по имени
FLOOD = (FloodWaitError, getattr(errors, "FloodPremiumWaitError", FloodWaitError))
FROZEN = getattr(errors, "FrozenMethodInvalidError", AuthKeyError)
FATAL = (UnauthorizedError, AuthKeyError, FROZEN)

STEP = 5                 # пауза между запросами, секунд
POLL = 120               # опрос канала без подписки
POLL_LIVE = 600          # подстраховка для подписанных
JOIN_GAP = (90, 240)     # пауза между подписками
JOINS_PER_DAY = 20
BACKFILL = 200           # сколько прошлых постов взять при добавлении
BACKFILL_DAYS = 30
MAX_CHANNELS = 100
HISTORY_CHANNELS = 40    # потолок каналов на один поиск по истории
HOUR, DAY = 3600, 86400

_NAME_RE = re.compile(r"[a-z][a-z0-9_]{3,31}")
_LINK_RE = re.compile(r"^(?:https?://)?(?:www\.)?(?:t|telegram)\.me/", re.I)


def parse_ref(raw: str) -> str | None:
    """@имя, ссылка на канал или пост -> 'имя'; пригласительная ссылка -> '+код'."""
    s = raw.strip().strip(",;")
    was_link = bool(_LINK_RE.match(s))
    s = _LINK_RE.sub("", s)
    if s.startswith("joinchat/"):
        s = "+" + s.removeprefix("joinchat/")
    if s.startswith("+") and was_link:
        code = re.split(r"[/?#]", s[1:])[0]
        return "+" + code if re.fullmatch(r"[\w-]{8,}", code) else None
    if was_link:
        s = s.removeprefix("s/")
    name = re.split(r"[/?#]", s.lstrip("@"))[0].lower()
    return name if _NAME_RE.fullmatch(name) and name not in ("joinchat", "addlist", "share") else None


def ref_title(ch: dict) -> str:
    if ch.get("title"):
        return ch["title"]
    return "закрытый канал" if ch["ref"].startswith("+") else "@" + ch["ref"]


def post_link(ch: dict, msg_id: int) -> str:
    return f"https://t.me/{ch['username']}/{msg_id}" if ch["username"] else f"https://t.me/c/{ch['tg_id']}/{msg_id}"


def _rich(node, urls: list[str]) -> str:
    """Текст «богатого» поста: он приходит деревом блоков, обычное поле текста в нём может быть пустым."""
    if isinstance(node, list):
        return "\n".join(filter(None, (_rich(x, urls) for x in node)))
    if not isinstance(node, dict):
        return ""
    if isinstance(node.get("url"), str):
        urls.append(node["url"])
    if node.get("_") == "TextConcat":  # куски одной строки: «Infer» + жирное «aft»
        return "".join(_rich(x, urls) for x in node["texts"])
    out = []
    for key, val in node.items():
        if isinstance(val, str):
            if key in ("text", "title", "description"):
                out.append(val)
        else:
            out.append(_rich(val, urls))
    return "\n".join(filter(None, out))


def post_content(m) -> tuple[str, list[str]]:
    """(текст поста, ссылки, спрятанные в тексте и кнопках)."""
    urls = [e.url for e in (m.entities or []) if getattr(e, "url", None)]
    for row in getattr(m.reply_markup, "rows", None) or []:
        for b in row.buttons:
            # в новых версиях Telethon адрес лежит в b.type, в старых прямо в кнопке
            url = getattr(b, "url", None) or getattr(getattr(b, "type", None), "url", None)
            if url:
                urls.append(url)
    text = m.message or ""
    if rich := getattr(m, "rich_message", None):
        body = _rich(rich.to_dict()["blocks"], urls)
        text = text if len(text) > len(body) else body
    return text.strip(), urls


def _username(ent) -> str | None:
    """У канала с несколькими именами основное поле бывает пустым."""
    more = [u.username for u in getattr(ent, "usernames", None) or [] if getattr(u, "active", False)]
    return getattr(ent, "username", None) or (more[0] if more else None)


def _join_chats(result) -> list | None:
    """Ответ на подписку в старых и новых версиях Telethon. None — нужно подтверждение человеком."""
    if hasattr(result, "query_id"):  # канал просит пройти проверку в мини-приложении
        return None
    return list(getattr(getattr(result, "updates", result), "chats", None) or [])


class Watcher:
    def __init__(self, cfg, db, own_ids=lambda: (), notify=None, client_factory=None):
        self.cfg = cfg
        self.store = WatchStore(db.conn)
        self.own_ids = own_ids      # id её собственных каналов: их ведёт основной сборщик
        self.notify = notify        # async (text) -> None
        self.session_file = os.path.join(os.path.dirname(cfg.db_path) or ".", "watch_session.txt")
        self.keep_days = max(7, int(os.getenv("WATCH_KEEP_DAYS", "90") or 90))
        self._factory = client_factory or self._make_client
        self.client = None
        self.ready = False
        self.lock = asyncio.Lock()
        self._ids: set[int] = set()   # каналы, чьи события принимаем
        self._pause_until = 0
        self._cleaned = 0
        self._phone = self._code_hash = None

    # ---------- сессия и вход ----------

    def _make_client(self, session: str):
        return TelegramClient(
            StringSession(session), self.cfg.api_id, self.cfg.api_hash,
            device_model="Aktual watch", flood_sleep_threshold=0,
        )

    def _read_session(self) -> str:
        try:
            with open(self.session_file) as f:
                return f.read().strip()
        except FileNotFoundError:
            return ""

    def _save_session(self):
        os.makedirs(os.path.dirname(self.session_file) or ".", exist_ok=True)
        tmp = self.session_file + ".tmp"
        with os.fdopen(os.open(tmp, os.O_WRONLY | os.O_CREAT | os.O_TRUNC, 0o600), "w") as f:
            f.write(self.client.session.save())
        os.replace(tmp, self.session_file)

    def _drop_session(self):
        try:
            os.remove(self.session_file)
        except FileNotFoundError:
            pass

    async def _connect(self):
        """Подключиться по сохранённой сессии. Без файла сессии ничего не делает."""
        session = self._read_session()
        if not session:
            return
        self.client = self._factory(session)
        try:
            await self.client.connect()
            alive = await self.client.is_user_authorized()
        except FATAL:
            alive = False
        except Exception:
            self.client = None  # нет связи: цикл попробует ещё раз
            raise
        if alive:
            await self._go()
        else:
            await self._lost("Telegram завершил сессию")

    async def _go(self):
        self._pause_until = int(await self.store.get("pause_until", "0"))
        self._ids = {c["tg_id"] for c in await self.store.readable()}
        self.client.add_event_handler(self._on_message, events.NewMessage())
        self.client.add_event_handler(self._on_message, events.MessageEdited())
        self.client.add_event_handler(self._on_deleted, events.MessageDeleted())
        self.ready = True

    async def _lost(self, why: str):
        self.ready = False
        self._drop_session()
        client, self.client = self.client, None
        try:
            await client.disconnect()
        except Exception:
            log.exception("отключение")
        await self._tell(f"⚠️ Аккаунт для чужих каналов отключился: {why}. Подключить заново: /watch_login")

    async def _tell(self, text: str):
        if self.notify:
            try:
                await self.notify(text)
            except Exception:
                log.exception("не смог написать админу")

    async def login_send_code(self, phone: str):
        digits = re.sub(r"\D", "", phone)
        if not 7 <= len(digits) <= 15:
            raise ValueError("Не похоже на номер. Нужен вид +380XXXXXXXXX")
        async with self.lock:
            if self.client:
                await self.client.disconnect()
            self.client = self._factory("")
            await self.client.connect()
            sent = await self.client.send_code_request("+" + digits)
        self._phone, self._code_hash = "+" + digits, sent.phone_code_hash

    async def login_code(self, code: str) -> bool:
        """True — вход завершён, False — нужен облачный пароль."""
        try:
            await self.client.sign_in(
                self._phone, re.sub(r"\D", "", code), phone_code_hash=self._code_hash)
        except SessionPasswordNeededError:
            return False
        await self._finish_login()
        return True

    async def login_password(self, password: str):
        await self.client.sign_in(password=password)
        await self._finish_login()

    async def _finish_login(self):
        me = await self.client.get_me()
        async with self.lock:
            if me.id in self.cfg.admin_ids:
                await self.client.log_out()
                self.client = None
                raise ValueError(
                    "это твой личный аккаунт, из него я сразу вышел. "
                    "Для чужих каналов нужен отдельный аккаунт"
                )
            self._save_session()
            if await self.store.get("account_id") != str(me.id):
                await self.store.forget_account()
                for key in ("pause_until", "next_open", "next_join"):
                    await self.store.set(key, 0)
                await self.store.set("account_id", me.id)
            await self._go()

    async def logout(self):
        async with self.lock:
            self.ready = False
            self._drop_session()
            if self.client:
                try:
                    if not self.client.is_connected():
                        await self.client.connect()
                    await self.client.log_out()
                finally:
                    self.client = None

    async def stop(self):
        self.ready = False
        if self.client:
            await self.client.disconnect()

    # ---------- события ----------

    async def _on_message(self, event):
        try:
            tg_id, _ = utils.resolve_id(event.chat_id)
            if tg_id in self._ids:
                # last_id здесь не двигаем: пропущенное между событиями доберёт опрос
                await self._save(tg_id, [event.message], int(time.time()))
        except Exception:
            log.exception("новый пост")

    async def _on_deleted(self, event):
        try:
            if event.chat_id is None:
                return
            tg_id, _ = utils.resolve_id(event.chat_id)
            if tg_id in self._ids:
                await self.store.delete_posts(tg_id, list(event.deleted_ids))
        except Exception:
            log.exception("удалённый пост")

    async def _save(self, tg_id: int, messages, seen_at: int | None):
        rows = []
        for m in messages:
            if getattr(m, "action", None) is not None:
                continue
            terms, links = fingerprint(*post_content(m))
            # пустой отпечаток нужен только правке: вдруг из поста убрали текст
            if terms or links or getattr(m, "edit_date", None):
                rows.append((tg_id, m.id, int(m.date.timestamp()), seen_at, terms, links))
        await self.store.put_posts(rows)

    # ---------- фоновый цикл ----------

    async def run(self):
        while True:
            try:
                if self.client is None and self._read_session():
                    async with self.lock:
                        if self.client is None:
                            await self._connect()
                await self.step()
            except asyncio.CancelledError:
                raise
            except Exception:
                log.exception("цикл чтения каналов")
                await asyncio.sleep(30)
            await asyncio.sleep(STEP)

    async def step(self) -> str | None:
        """Не больше одного действия за раз. Возвращает его имя (для тестов и логов)."""
        if not self.ready:
            return None
        async with self.lock:
            now = int(time.time())
            if not self.ready or now < self._pause_until:
                return None
            try:
                if not self.client.is_connected():
                    await self.client.connect()
                return await self._act(now)
            except FLOOD as e:
                await self._pause(e.seconds)
                return "pause"
            except FATAL as e:
                await self._lost("Telegram заморозил его" if type(e) is FROZEN else type(e).__name__)
                return "lost"

    async def _act(self, now: int) -> str | None:
        if now - self._cleaned > DAY:
            await self.store.cleanup(now - self.keep_days * DAY)
            self._cleaned = now
        # лимиты у Telegram свои на каждое действие: пауза на поиск канала по имени
        # или на подписку не должна останавливать чтение уже открытых
        if now >= int(await self.store.get("next_open", "0")) and (ch := await self.store.next_new(now)):
            try:
                await self._open(ch, now)
            except FLOOD as e:
                await self._postpone("next_open", e.seconds)
            return "open"
        if await self._can_join(now) and (ch := await self.store.next_join()):
            try:
                await self._join(ch)
            except FLOOD as e:
                await self._postpone("next_join", e.seconds)
            return "join"
        if ch := await self.store.next_poll(now, POLL, POLL_LIVE):
            await self._poll(ch, now)
            return "poll"
        return None

    async def _postpone(self, key: str, seconds: int):
        log.warning("%s: пауза %s с по просьбе Telegram", key, seconds)
        await self.store.set(key, int(time.time()) + seconds + 5)

    async def _pause(self, seconds: int):
        """Telegram попросил не читать: молчим весь срок и немного сверху."""
        self._pause_until = int(time.time()) + seconds + 5
        await self.store.set("pause_until", self._pause_until)
        log.warning("пауза %s с по просьбе Telegram", seconds)
        if seconds >= HOUR:
            await self._tell(
                f"⏸ Telegram попросил аккаунт для чужих каналов подождать {seconds // 60} мин. "
                "Посты подписанных каналов приходят как раньше, остальное продолжу сам."
            )

    @staticmethod
    def _peer(ch: dict) -> InputPeerChannel:
        # по id и ключу, а не по имени: поиск канала по имени у Telegram строго ограничен
        return InputPeerChannel(ch["tg_id"], ch["access_hash"])

    async def _bad(self, ch: dict, error: str, retry: int = DAY):
        await self.store.update(ch["id"], status="bad", error=error, retry_at=int(time.time()) + retry)
        self._ids.discard(ch["tg_id"])
        if ch["error"] != error:
            await self._tell(f"⚠️ {ref_title(ch)}: {error}")

    async def _open(self, ch: dict, now: int):
        """Найти канал, взять последние посты, поставить на чтение."""
        joined = 0
        try:
            if ch["ref"].startswith("+"):
                invite = await self.client(CheckChatInviteRequest(ch["ref"][1:]))
                ent = getattr(invite, "chat", None)
                if ent is None or getattr(ent, "left", False):
                    if getattr(invite, "megagroup", False) or not getattr(invite, "broadcast", True):
                        await self._bad(ch, "это чат, а не канал", 365 * DAY)
                        return
                    if getattr(invite, "subscription_pricing", None):
                        await self._bad(ch, "вход платный, такие каналы не беру", 365 * DAY)
                        return
                    if not await self._can_join(now):
                        await self.store.update(
                            ch["id"], retry_at=int(await self.store.get("next_join", "0")) or now + HOUR)
                        return
                    await self._count_join(now)
                    chats = _join_chats(await self.client(ImportChatInviteRequest(ch["ref"][1:])))
                    if not chats:
                        await self._bad(ch, "канал просит проверку: подпишись на него с этого аккаунта сама")
                        return
                    ent, joined = chats[0], 1
            else:
                ent = await self.client.get_entity(ch["ref"])
        except InviteRequestSentError:
            await self.store.update(
                ch["id"], status="wait", error="заявка отправлена, жду админа канала", retry_at=now + HOUR)
            return
        except (InviteHashExpiredError, InviteHashInvalidError):
            await self._bad(ch, "ссылка-приглашение больше не работает", 365 * DAY)
            return
        except (ValueError, UsernameInvalidError) as e:
            if "unsuccessful" in str(e):  # Telethon исчерпал попытки: сбой связи, а не плохое имя
                await self.store.update(ch["id"], retry_at=now + 300)
                return
            await self._bad(ch, "такого канала нет, проверь имя")
            return
        except (ChannelPrivateError, ChannelInvalidError):
            await self._bad(ch, "канал закрыт для этого аккаунта, нужна ссылка-приглашение")
            return
        except ChannelsTooMuchError:
            await self._bad(ch, "аккаунт упёрся в лимит подписок Telegram")
            return
        except (*FLOOD, *FATAL):
            raise
        except RPCError as e:
            await self._bad(ch, f"Telegram отказал: {type(e).__name__}", HOUR)
            return

        if not getattr(ent, "broadcast", False):
            await self._bad(ch, "это чат или человек, а не канал", 365 * DAY)
            return
        if ent.id in self.own_ids():
            await self.store.remove(ch)
            await self._tell(f"{ent.title}: это твой канал, он уже есть в /channels")
            return
        twin = await self.store.by_tg_id(ent.id)
        if twin and twin["id"] != ch["id"]:
            await self.store.remove({**ch, "tg_id": None})
            await self._tell(f"{ent.title}: этот канал уже есть в списке, #{twin['id']}")
            return
        if not joined and not getattr(ent, "left", True):
            joined = ch["joined"] or 2
        # сначала запоминаем канал, потом читаем: при обрыве найденное не потеряется
        await self.store.update(
            ch["id"], tg_id=ent.id, access_hash=ent.access_hash, title=ent.title,
            username=_username(ent), status="live" if joined else "poll",
            joined=joined, error=None, retry_at=0, polled_at=0,
        )
        self._ids.add(ent.id)

    async def _can_join(self, now: int) -> bool:
        if now < int(await self.store.get("next_join", "0")):
            return False
        day, _, n = (await self.store.get("joins", "-:0")).partition(":")
        return day != self._day(now) or int(n) < JOINS_PER_DAY

    async def _count_join(self, now: int):
        """Считаем до попытки: неудачная подписка для Telegram тоже подписка."""
        day, _, n = (await self.store.get("joins", "-:0")).partition(":")
        today = self._day(now)
        await self.store.set("joins", f"{today}:{int(n) + 1 if day == today else 1}")
        await self.store.set("next_join", now + random.randint(*JOIN_GAP))

    def _day(self, ts: int) -> str:
        return datetime.fromtimestamp(ts, self.cfg.tz).strftime("%Y%m%d")

    async def _join(self, ch: dict):
        await self._count_join(int(time.time()))
        try:
            chats = _join_chats(await self.client(JoinChannelRequest(self._peer(ch))))
            if chats is None:
                await self.store.update(ch["id"], retry_at=int(time.time()) + DAY)
                return
        except UserAlreadyParticipantError:
            pass
        except InviteRequestSentError:
            await self.store.update(ch["id"], retry_at=int(time.time()) + DAY)
            return
        except (*FLOOD, *FATAL):
            raise
        except RPCError as e:
            # подписаться не вышло, но читать опросом это не мешает
            log.warning("подписка на %s: %s", ch["ref"], type(e).__name__)
            await self.store.update(ch["id"], retry_at=int(time.time()) + DAY)
            return
        await self.store.update(ch["id"], status="live", joined=1)

    async def _poll(self, ch: dict, now: int):
        peer, last = self._peer(ch), ch["last_id"]
        # время опроса ставим сразу, чтобы сбойный канал не держал очередь
        await self.store.update(ch["id"], polled_at=now)
        got = []
        try:
            if last:
                async for m in self.client.iter_messages(peer, min_id=last, reverse=True, limit=300):
                    got.append(m)
            else:
                since = now - min(BACKFILL_DAYS, self.keep_days) * DAY
                async for m in self.client.iter_messages(peer, limit=BACKFILL):
                    last = max(last, m.id)
                    if m.date.timestamp() < since:
                        break
                    got.append(m)
        except (ChannelPrivateError, ChannelInvalidError):
            await self._bad(ch, "канал закрылся или заблокировал аккаунт")
            return
        except (*FLOOD, *FATAL):
            await self.store.update(ch["id"], polled_at=ch["polled_at"])
            raise
        except RPCError as e:
            log.warning("опрос %s: %s", ch["ref"], type(e).__name__)
            return
        # посты из прошлого не считаем в задержке
        await self._save(ch["tg_id"], got, now if ch["last_id"] else None)
        last = max([last, *(m.id for m in got)])
        if last != ch["last_id"]:
            await self.store.update(ch["id"], last_id=last)

    # ---------- команды ----------

    async def add(self, raw: str) -> dict:
        out = {"added": [], "known": [], "own": [], "wrong": [], "limit": False}
        own = {str(c).lower().rsplit("/", 1)[-1].lstrip("@") for c in self.cfg.channels}
        total = len(await self.store.channels())
        for token in raw.split():
            ref = parse_ref(token)
            if not ref:
                out["wrong"].append(token[:40])
            elif ref in own:
                out["own"].append("@" + ref)
            elif await self.store.find(ref):
                out["known"].append(ref)
            elif total >= MAX_CHANNELS:
                out["limit"] = True
            elif await self.store.add(ref):
                out["added"].append(ref)
                total += 1
        return out

    async def remove(self, raw: str) -> tuple[list[str], list[str]]:
        gone, missed = [], []
        for token in raw.replace(",", " ").split():
            ref = token if re.fullmatch(r"#\d+", token) else "#" + token if token.isdigit() else parse_ref(token)
            ch = await self.store.find(ref) if ref else None
            if not ch:
                missed.append(token[:40])
                continue
            async with self.lock:
                self._ids.discard(ch["tg_id"])
                await self.store.remove(ch)
                if ch["joined"] == 1 and self.ready and time.time() >= self._pause_until:
                    try:
                        await self.client(LeaveChannelRequest(self._peer(ch)))
                    except FLOOD as e:
                        await self._postpone("next_join", e.seconds)
                    except Exception:
                        log.exception("отписка от %s", ch["ref"])
            gone.append(ref_title(ch))
        return gone, missed

    async def who(self, q: Query) -> list[Match]:
        rows = await self.store.posts()
        return await asyncio.to_thread(find, rows, q)

    async def preview(self, matches: list[Match]) -> list[Match]:
        """Первая строка поста прямо из Telegram: в базе текста нет. Удалённые посты убирает."""
        if not self.ready or time.time() < self._pause_until:
            return matches
        chans = {c["tg_id"]: c for c in await self.store.readable()}
        gone = set()
        async with self.lock:
            try:
                for cid in dict.fromkeys(m.channel_id for m in matches):
                    if cid not in chans:
                        continue
                    part = [m for m in matches if m.channel_id == cid]
                    msgs = await self.client.get_messages(self._peer(chans[cid]), ids=[m.msg_id for m in part])
                    for m, msg in zip(part, msgs):
                        if msg is None:
                            gone.add((cid, m.msg_id))
                        else:
                            m.extra["line"] = post_content(msg)[0].split("\n", 1)[0][:90]
            except FLOOD as e:
                await self._pause(e.seconds)
            except Exception:
                log.exception("превью постов")
        for cid, mid in gone:
            await self.store.delete_posts(cid, [mid])
        return [m for m in matches if (m.channel_id, m.msg_id) not in gone]

    async def history(self, q: Query) -> tuple[list[Match], int, int, str]:
        """Поиск по всей истории каналов силами Telegram: (находки, проверено, всего, слова)."""
        if not self.ready:
            raise ValueError("Аккаунт для чужих каналов не подключён: /watch_login")
        if (left := self._pause_until - time.time()) > 0:
            raise ValueError(f"Telegram попросил подождать ещё {int(left // 60) + 1} мин")
        words = await asyncio.to_thread(search_words, await self.store.posts(), q)
        chans = await self.store.readable()
        found, done = [], 0
        async with self.lock:
            for ch in chans[:HISTORY_CHANNELS]:
                try:
                    async for m in self.client.iter_messages(self._peer(ch), search=words, limit=10):
                        terms, links = fingerprint(*post_content(m))
                        if covers(q, terms, links):
                            line = post_content(m)[0].split("\n", 1)[0][:90]
                            found.append(Match(ch["tg_id"], m.id, int(m.date.timestamp()),
                                               "topic", 1.0, {"line": line}))
                    done += 1
                except FLOOD as e:
                    await self._pause(e.seconds)
                    break
                except RPCError as e:
                    log.warning("поиск в %s: %s", ch["ref"], type(e).__name__)
                await asyncio.sleep(1)
        found.sort(key=lambda m: m.date)
        return found, done, len(chans), words

    async def status(self) -> dict:
        now = int(time.time())
        opens = int(await self.store.get("next_open", "0"))
        st = await self.store.stats(now - DAY)
        return st | {"ready": self.ready, "pause_until": self._pause_until if self._pause_until > now else 0,
                     "open_until": opens if opens > now else 0,
                     "channels": await self.store.channels()}
