"""Чтение чужих каналов и сверка. Настоящий аккаунт не нужен: вместо Telegram поддельный клиент."""

import asyncio
import os
import sqlite3
import stat
import sys
import tempfile
import time
from datetime import datetime, timezone
from types import SimpleNamespace as NS
from zoneinfo import ZoneInfo

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))

from telethon import errors, types  # noqa: E402
from telethon.tl.types import messages as tl_messages  # noqa: E402
from telethon.errors import (  # noqa: E402
    AuthKeyUnregisteredError,
    ChannelPrivateError,
    FloodWaitError,
    InviteRequestSentError,
)

from app import watch as watch_mod  # noqa: E402
from app.db import DB  # noqa: E402
from app.watch import Watcher, parse_ref  # noqa: E402
from app.watch_match import Query, find, fingerprint, url_key  # noqa: E402

NOW = int(time.time())
TZ = ZoneInfo("Europe/Kyiv")

INFERAFT = (
    "Бесплатный DeepSeek для вайбкодинга\n\nСервис Inferaft раздаёт 10 млн токенов в день на модель "
    "DeepSeek V4.1 Flash. Карта не нужна, хватит регистрации через GitHub. Акция идёт до 8 января, "
    "ключ подключается к Cursor и Cline за пару минут."
)
INFERAFT_2 = (
    "Нашли халявные токены: Inferaft даёт всем новым пользователям доступ к DeepSeek V4.1 Flash. "
    "В сутки можно потратить 10 миллионов токенов, банковскую карту не просят. Успеть нужно до 8 января."
)
NOISE = [
    "Биткоин обновил максимум недели и торгуется выше сопротивления. Аналитики ждут решения ФРС по ставке.",
    "Тестнет новой сети второго уровня открыт для всех. Выполняйте задания, собирайте поинты до 8 января.",
    "Google выпустила обновление Gemini: модель быстрее отвечает и лучше пишет код. Доступ бесплатный.",
    "Хакеры вывели 12 млн долларов из протокола кредитования. Команда остановила контракты и ведёт расследование.",
    "Подборка вакансий на неделю: разработчик Solidity, комьюнити-менеджер, дизайнер интерфейсов.",
    "Telegram обновил подарки: коллекционные номера теперь можно продать на маркетплейсе за звёзды.",
    "Вышел релиз кошелька с поддержкой новых сетей. Комиссии внутри приложения снижены вдвое до конца января.",
    "Ретродроп за активность в прошлом году: проверьте кошелёк, клейм открыт до пятницы, нужна сеть Base.",
    "OpenAI меняет тарифы на API: токены на старые модели дорожают, на новые дешевеют.",
    "Регулятор одобрил заявку биржи на лицензию. Работать с местными клиентами компания начнёт весной.",
]


def row(cid, mid, text, date=NOW, urls=()):
    terms, links = fingerprint(text, urls)
    return dict(channel_id=cid, msg_id=mid, date=date, terms=terms, links=links)


def corpus():
    rows = [row(c, 100 + i, t + f" Выпуск номер {c * 100 + i}.", NOW - 5000 - i)
            for c in range(1, 6) for i, t in enumerate(NOISE)]
    rows.append(row(2, 1, INFERAFT_2, NOW - 100, ["https://inferaft.com/?ref=abc&utm_source=tg"]))
    rows.append(row(3, 1, "Обзор тарифов Inferaft и ещё трёх провайдеров", NOW - 50, ["https://inferaft.com/pricing"]))
    return rows


def kinds(q, rows=None):
    return {(m.channel_id, m.msg_id): m.kind for m in find(rows or corpus(), q)}


def test_refs():
    ok = {"@ForkLog": "forklog", "https://t.me/forklog": "forklog", "t.me/s/forklog/123": "forklog",
          "forklog,": "forklog", "https://telegram.me/ForkLog?x=1": "forklog",
          "https://t.me/+AbCdEf12345": "+AbCdEf12345", "t.me/joinchat/AbCdEf12345": "+AbCdEf12345"}
    for raw, want in ok.items():
        assert parse_ref(raw) == want, raw
    for bad in ("+380501234567", "привет", "@ab", "https://example.com/x", "t.me/addlist/xyz", "#3", "+1"):
        assert parse_ref(bad) is None, bad


def test_match():
    assert url_key("http://www.Example.com/a/?utm_source=x&ref=1&id=2") == "example.com/a?id=2"
    assert url_key("https://t.me/s/ForkLog/12") == url_key("t.me/forklog/12")

    # ссылка: реферальный хвост не мешает, другая страница сайта помечается слабее
    got = kinds(Query.parse("https://inferaft.com"))
    assert got[(2, 1)] == "link" and got[(3, 1)] in ("topic", "site") and len(got) == 2
    assert kinds(Query.parse("inferaft.com"))[(2, 1)] == "link"
    # тема словами в другой форме
    assert (2, 1) in kinds(Query.parse("бесплатные токены Inferaft"))
    assert set(kinds(Query.parse("ретродропы"))) == {(c, 107) for c in range(1, 6)}
    # пересказ той же новости находится, посторонние посты нет
    got = kinds(Query.parse(INFERAFT))
    assert (2, 1) in got and all(m == 1 for _, m in got), got
    assert kinds(Query.parse(INFERAFT_2))[(2, 1)] == "text"
    # лишнее слово, которого нет ни в одном посте, не мешает найти название
    assert (2, 1) in kinds(Query.parse("Inferaft хакатон"))
    # чего не было, то не находится
    assert not kinds(Query.parse("Kaggle конкурс агентов"))
    assert not kinds(Query.parse(
        "Vercel открыл бесплатный веб-поиск Parallel в AI Gateway до конца января, лимит тысяча запросов"))
    assert Query.parse("и на в").empty

    # ссылка из подписи канала темой не считается
    footer = [row(1, i, f"Новость {w}", NOW - i, ["https://ads.example/chat"])
              for i, w in enumerate("альфа бета гамма дельта эпсилон дзета".split())]
    assert not kinds(Query.parse("https://ads.example/chat"), footer)
    # бот как тема
    assert kinds(Query.parse("t.me/freebiebot"), [row(1, 1, "Новый @FreebieBot раздаёт звёзды")])
    # по отпечатку текст не прочитать
    terms, links = fingerprint(INFERAFT)
    assert "Inferaft".encode() not in terms and "токен".encode() not in terms and links == ""


# ---------- поддельный Telegram ----------

def msg(i, text, date=None, **kw):
    """Настоящий объект Telethon, чтобы имена полей проверялись вместе с библиотекой."""
    return types.Message(id=i, peer_id=types.PeerChannel(1), message=text,
                         date=datetime.fromtimestamp(date or NOW, timezone.utc), **kw)


class Fake:
    """Каналы: имя -> (id, посты). Считает запросы и умеет отказывать."""

    def __init__(self, channels, me=777):
        self.world, self.me, self.calls, self.fail = channels, me, [], {}
        self.handlers, self.connected, self.authorized, self.joined = [], False, True, set()
        self.webview, self.price = False, None
        self.session = NS(save=lambda: "SECRET-SESSION")

    def _hit(self, name, *a):
        self.calls.append((name, *a))
        if errs := self.fail.get(name):
            err = errs.pop(0)
            if err:
                raise err

    def is_connected(self):
        return self.connected

    async def connect(self):
        self.connected = True

    async def disconnect(self):
        self.connected = False

    async def is_user_authorized(self):
        return self.authorized

    async def get_me(self):
        return NS(id=self.me)

    async def log_out(self):
        self._hit("log_out")

    async def send_code_request(self, phone):
        self._hit("code", phone)
        return NS(phone_code_hash="h")

    async def sign_in(self, phone=None, code=None, *, password=None, phone_code_hash=None):
        self._hit("sign_in", code or "password")

    def add_event_handler(self, fn, event):
        self.handlers.append((fn, type(event).__name__))

    def _ent(self, name):
        cid = self.world[name][0]
        return types.Channel(
            id=cid, access_hash=cid * 7, title=name.title(), photo=types.ChatPhotoEmpty(),
            username=None if name == "closed" else name, date=datetime.now(timezone.utc),
            broadcast=not name.startswith("chat"), left=cid not in self.joined)

    async def get_entity(self, name):
        self._hit("resolve", name)
        if name not in self.world:
            raise ValueError("No user has that username")
        return self._ent(name)

    def _posts(self, peer):
        assert peer.access_hash == peer.channel_id * 7
        return next(p for i, p in self.world.values() if i == peer.channel_id)

    async def iter_messages(self, peer, limit=None, min_id=0, reverse=False, search=None):
        self._hit("search" if search else "read", peer.channel_id)
        items = [m for m in self._posts(peer) if m.id > min_id
                 and (not search or all(w in m.message.lower() for w in search.lower().split()))]
        for m in sorted(items, key=lambda m: m.id, reverse=not reverse)[:limit]:
            yield m

    async def get_messages(self, peer, ids):
        self._hit("get", peer.channel_id)
        have = {m.id: m for m in self._posts(peer)}
        return [have.get(i) for i in ids]

    async def __call__(self, req):
        name = type(req).__name__
        self._hit(name)
        if name == "JoinChannelRequest":
            if self.webview:
                return tl_messages.ChatInviteJoinResultWebView(bot_id=1, query_id=2, users=[])
            self.joined.add(req.channel.channel_id)
            return self._joined([])
        if name == "CheckChatInviteRequest":
            return types.ChatInvite(title="Closed", photo=types.PhotoEmpty(0), participants_count=5,
                                    color=0, channel=True, broadcast=True, subscription_pricing=self.price)
        if name == "ImportChatInviteRequest":
            self.joined.add(self.world["closed"][0])
            return self._joined([self._ent("closed")])

    @staticmethod
    def _joined(chats):
        return tl_messages.ChatInviteJoinResultOk(updates=types.Updates(
            updates=[], users=[], chats=chats, date=datetime.now(timezone.utc), seq=0))

    async def push(self, cid, m, kind="NewMessage"):
        for fn, name in self.handlers:
            if name == kind:
                await fn(NS(chat_id=-(10**12 + cid), message=m, deleted_ids=[getattr(m, "id", m)]))


def world():
    return {
        "forklog": (11, [msg(5 + i, NOISE[i], NOW - 900 + i) for i in range(5)] + [msg(1, "старое", NOW - 90 * 86400)]),
        "retro": (12, [msg(5, INFERAFT_2, NOW - 600)]),
        "closed": (13, [msg(1, "Закрытая новость про Kaggle", NOW - 60)]),
        "chatik": (14, []),
        "mine": (15, []),
    }


async def setup(d, client, cfg_kw=None):
    db = await DB.open(os.path.join(d, "actual.db"))
    cfg = NS(db_path=os.path.join(d, "actual.db"), api_id=1, api_hash="x", admin_ids=[42],
             channels=["@MyOwn"], tz=TZ, **(cfg_kw or {}))
    said = []

    async def notify(text):
        said.append(text)

    w = Watcher(cfg, db, own_ids=lambda: {15}, notify=notify, client_factory=lambda s: client)
    await w.store.init()
    return db, w, said


async def login(w):
    await w.login_send_code("+380 50 123-45-67")
    assert await w.login_code("1 2 3 4 5")


async def drain(w, n=40):
    """Прогнать цикл, пока есть работа. Паузу между подписками считаем прошедшей."""
    done = []
    for _ in range(n):
        await w.store.set("next_join", 0)
        done.append(await w.step())
        if done[-1] is None:
            break
    return done


def run(scenario):
    with tempfile.TemporaryDirectory() as d:
        asyncio.run(scenario(d))


def test_reading():
    async def go(d):
        tg = Fake(world())
        db, w, said = await setup(d, tg)
        r = await w.add("@ForkLog t.me/retro https://t.me/+AbCdEf12345 @chatik @mine @nosuch @MyOwn привет @forklog")
        assert r["added"] == ["forklog", "retro", "+AbCdEf12345", "chatik", "mine", "nosuch"]
        assert r["own"] == ["@myown"] and r["wrong"] == ["привет"] and r["known"] == ["forklog"]
        assert await w.step() is None  # без аккаунта к Telegram не ходит
        await login(w)
        f = os.path.join(d, "watch_session.txt")
        assert stat.S_IMODE(os.stat(f).st_mode) == 0o600
        steps = await drain(w)
        assert steps.count("join") == 2, steps
        chans = {c["ref"]: c for c in await w.store.channels()}
        assert [chans[x]["status"] for x in ("forklog", "retro", "+AbCdEf12345")] == ["live"] * 3
        assert chans["forklog"]["n"] == 5 and chans["forklog"]["last_id"] == 9  # старше месяца не берём
        assert chans["chatik"]["status"] == chans["nosuch"]["status"] == "bad" and "mine" not in chans
        assert any("это чат" in s for s in said) and any("такого канала нет" in s for s in said)
        n = len(said)
        assert await w.step() is None and len(said) == n  # повторных запросов и сообщений нет

        # новый пост приходит событием, повтор и правка не дают дубля
        new = msg(20, "Срочно: Kaggle запустил конкурс агентов")
        tg.world["forklog"][1].append(new)
        await tg.push(11, new)
        await tg.push(11, new)
        assert (await w.status())["lag"] is not None
        assert [m.msg_id for m in await w.who(Query.parse("конкурс агентов"))] == [20]
        await tg.push(11, msg(20, "Срочно: Kaggle отменил хакатон", edit_date=1), "MessageEdited")
        assert not await w.who(Query.parse("конкурс агентов"))
        assert (await w.status())["n"] == 5 + 1 + 1 + 1
        await tg.push(99, msg(1, "чужой канал не из списка"))
        assert (await w.status())["n"] == 8

        # связь пропала, пост 21 не пришёл событием, пост 22 пришёл: опрос добирает 21
        tg.world["forklog"][1].extend([msg(21, "Пропущенный пост про Solana"), msg(22, "Пост после обрыва")])
        await tg.push(11, msg(22, "Пост после обрыва"))
        assert not await w.who(Query.parse("Solana"))
        await db.conn.execute("UPDATE watch_channels SET polled_at=0")
        await drain(w)
        assert [m.msg_id for m in await w.who(Query.parse("Solana"))] == [21]

        # превью берётся из Telegram, удалённый пост уходит из сверки
        top = await w.preview(await w.who(Query.parse("https://inferaft.com")))
        assert top[0].extra["line"].startswith("Нашли халявные токены")
        tg.world["retro"][1].clear()
        assert await w.preview(await w.who(Query.parse("inferaft"))) == []
        assert not await w.who(Query.parse("inferaft"))
        await tg.push(11, 21, "MessageDeleted")
        assert not await w.who(Query.parse("Solana"))

        # в таблицы её каналов ничего не попало, текста чужих постов в файле базы нет
        assert await db.get_posts(0, NOW * 2) == [] and await db.channels() == []
        await db.conn.commit()
        raw = open(os.path.join(d, "actual.db"), "rb").read()
        assert "сопротивления".encode() not in raw and "Kaggle".encode() not in raw

        # убрать канал: посты стёрты, аккаунт отписан
        gone, missed = await w.remove("@forklog @unknown")
        assert gone == ["Forklog"] and missed == ["@unknown"]
        assert ("LeaveChannelRequest",) in tg.calls and (await w.status())["n"] == 1
        await tg.push(11, msg(30, "после удаления"))
        assert (await w.status())["n"] == 1
        await db.close()
    run(go)


def test_history():
    async def go(d):
        tg = Fake(world())
        db, w, _ = await setup(d, tg)
        await w.add("forklog retro")
        await login(w)
        await drain(w)
        tg.world["forklog"][1].append(msg(2000, "Давняя статья про Inferaft", NOW - 200 * 86400))
        found, done, total, words = await w.history(Query.parse("Inferaft"))
        assert [f.msg_id for f in found] == [2000, 5] and (done, total) == (2, 2) and words == "inferaft"
        tg.fail["search"] = [FloodWaitError(None, 300)]
        found, done, total, _ = await w.history(Query.parse("Inferaft"))
        assert (found, done, total) == ([], 0, 2)
        try:
            await w.history(Query.parse("Inferaft"))
        except ValueError as e:
            assert "подождать" in str(e)
        else:
            raise AssertionError("во время паузы искать нельзя")
        await db.close()

    async def no_sleep(_):
        pass
    real = watch_mod.asyncio
    watch_mod.asyncio = NS(**{k: getattr(real, k) for k in ("Lock", "to_thread")}, sleep=no_sleep)
    try:
        run(go)
    finally:
        watch_mod.asyncio = real


def test_limits_and_failures():
    async def go(d):
        tg = Fake(world())
        db, w, said = await setup(d, tg)
        await w.add("forklog retro")
        await login(w)
        # лимит на поиск имени откладывает только новые каналы
        tg.fail["resolve"] = [None, FloodWaitError(None, 7200)]
        assert await w.step() == "open" and await w.step() == "open"
        assert (await w.status())["open_until"] > NOW + 7000
        tg.fail["JoinChannelRequest"] = [FloodWaitError(None, 500)]
        assert await w.step() == "join"
        assert int(await w.store.get("next_join")) > NOW + 400
        assert await w.step() == "poll"          # а чтение открытого идёт дальше
        # лимит на чтение: полная тишина до срока, он переживает перезапуск
        await db.conn.execute("UPDATE watch_channels SET polled_at=0")
        tg.fail["read"] = [FloodWaitError(None, 4000)]
        assert await w.step() == "pause"
        n = len(tg.calls)
        assert await w.step() is None and len(tg.calls) == n
        assert any("подождать 66 мин" in s for s in said)
        w2 = Watcher(w.cfg, db, client_factory=lambda s: tg)
        await w2._connect()
        assert w2.ready and await w2.step() is None and len(tg.calls) == n
        # после паузы: канал закрылся
        w._pause_until = 0
        tg.fail["read"] = [ChannelPrivateError(None)]
        assert await w.step() == "poll"
        assert (await w.store.find("forklog"))["status"] == "bad" and "закрылся" in said[-1]
        # сессию завершили в Telegram
        await w.store.set("next_open", 0)
        await w.store.update(1, retry_at=0)
        tg.fail["resolve"] = [AuthKeyUnregisteredError(None)]
        assert await w.step() == "lost"
        assert not w.ready and not os.path.exists(w.session_file) and "/watch_login" in said[-1]
        assert await w.step() is None
        # другой аккаунт: каналы открываются заново, список сохранён
        w._factory = lambda s: Fake(world(), me=778)
        await login(w)
        assert {c["status"] for c in await w.store.channels()} == {"new"}
        await db.close()
    run(go)


def test_odd_answers():
    async def go(d):
        tg = Fake(world())
        db, w, said = await setup(d, tg)
        await login(w)
        # платный канал: не вступаем
        tg.price = types.StarsSubscriptionPricing(period=1, amount=100)
        await w.add("https://t.me/+AbCdEf12345")
        await w.step()
        assert ("ImportChatInviteRequest",) not in tg.calls and "платный" in said[-1]
        # канал с проверкой: подписки нет, но читаем опросом
        tg.webview = True
        await w.add("retro")
        await drain(w)
        assert (await w.store.find("retro"))["status"] == "poll" and (await w.status())["n"] == 1
        # сбой связи не превращается в «такого канала нет»
        tg.fail["resolve"] = [ValueError("Request was unsuccessful 5 time(s)")]
        n = len(said)
        await w.add("forklog")
        await w.step()
        assert (await w.store.find("forklog"))["status"] == "new" and len(said) == n
        # скрытые ссылки и кнопки, служебные сообщения
        kb = types.ReplyInlineMarkup([types.KeyboardInlineButtonRow([
            types.KeyboardInlineButton("Открыть", types.InlineButtonTypeUrl("https://btn.example/a"))])])
        old_kb = NS(rows=[NS(buttons=[NS(url="https://old.example/c")])])  # Telethon до смены кнопок
        assert watch_mod.post_content(msg(1, "x", reply_markup=old_kb))[1] == ["https://old.example/c"]
        await tg.push(12, msg(50, "Тык", reply_markup=kb, entities=[types.MessageEntityTextUrl(0, 3, "https://hid.example/b")]))
        await tg.push(12, types.MessageService(id=51, peer_id=types.PeerChannel(12), date=datetime.now(timezone.utc),
                                               action=types.MessageActionPinMessage()))
        for u in ("https://btn.example/a", "hid.example/b"):
            assert [m.msg_id for m in await w.who(Query.parse(u))] == [50]
        assert (await w.status())["n"] == 2
        # «богатый» пост: текст лежит блоками, обычное поле пустое
        line = types.TextConcat([types.TextPlain("Проект Infer"), types.TextBold(types.TextPlain("aft")),
                                 types.TextUrl(types.TextPlain(" тут"), "https://rich.example/z", 0)])
        rich = types.RichMessage(blocks=[types.PageBlockParagraph(line), types.PageBlockList(
            [types.PageListItemText(types.TextPlain("раздаёт гранты"))])], photos=[], documents=[])
        await tg.push(12, msg(60, "", rich_message=rich))
        for query in ("inferaft гранты", "https://rich.example/z"):
            assert 60 in [m.msg_id for m in await w.who(Query.parse(query))], query
        # канал с несколькими именами
        assert watch_mod._username(NS(username=None, usernames=[types.Username("a1"), types.Username("b2", active=True)])) == "b2"
        # другие виды лимита и заморозка
        await db.conn.execute("UPDATE watch_channels SET polled_at=0")
        tg.fail["read"] = [errors.FloodPremiumWaitError(None, 100)]
        assert await w.step() == "pause"
        w._pause_until = 0
        tg.fail["read"] = [errors.FrozenMethodInvalidError(None)]
        assert await w.step() == "lost" and "заморозил" in said[-1]
        await db.close()
    run(go)


def test_accounts():
    async def go(d):
        # личный аккаунт не берём
        tg = Fake(world(), me=42)
        db, w, _ = await setup(d, tg)
        await w.login_send_code("380501234567")
        try:
            await w.login_code("12345")
        except ValueError as e:
            assert "личный" in str(e)
        else:
            raise AssertionError
        assert ("log_out",) in tg.calls and not w.ready and not os.path.exists(w.session_file)
        # нет связи при запуске: сессия цела, следующая попытка удаётся
        with open(w.session_file, "w") as f:
            f.write("s")
        tg2 = Fake(world())
        real = tg2.connect

        async def down():
            raise ConnectionError
        tg2.connect, w._factory = down, lambda s: tg2
        try:
            await w._connect()
        except ConnectionError:
            pass
        assert w.client is None and os.path.exists(w.session_file)
        tg2.connect = real
        await w._connect()
        assert w.ready
        # заявка в закрытый канал ждёт админа
        tg2.fail["ImportChatInviteRequest"] = [InviteRequestSentError(None)]
        await w.add("https://t.me/+AbCdEf12345")
        assert await w.step() == "open"
        assert (await w.store.channels())[0]["status"] == "wait"
        await w.logout()
        assert not w.ready and not os.path.exists(w.session_file) and len(await w.store.channels()) == 1
        # дневной потолок подписок
        await w.store.set("joins", f"{w._day(NOW)}:20")
        await w.store.set("next_join", 0)
        assert not await w._can_join(NOW) and await w._can_join(NOW + 2 * 86400)
        await db.close()
    run(go)


def test_migration():
    """База прошлой версии: старые данные целы, повторный запуск безопасен."""
    async def go(d):
        path = os.path.join(d, "actual.db")
        db = await DB.open(path)
        await db.upsert_channel(1, "ch", "Канал")
        await db.upsert_post(dict(channel_id=1, msg_id=1, date=NOW, text="мой пост", views=1, forwards=0,
                                  reactions=0, replies=0, media=None, link="x"))
        await db.commit()
        await db.close()
        for _ in range(2):
            db, w, _ = await setup(d, Fake(world()))
            await w.add("forklog")
            assert len(await db.get_posts(0, NOW + 60)) == 1 and len(await w.store.channels()) == 1
            await db.close()
        con = sqlite3.connect(path)
        assert con.execute("PRAGMA integrity_check").fetchone()[0] == "ok"
        con.close()
    run(go)


if __name__ == "__main__":
    for name, fn in list(globals().items()):
        if name.startswith("test_"):
            fn()
    print("ok")
