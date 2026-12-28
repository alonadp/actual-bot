"""Команды чужих каналов через настоящий диспетчер aiogram, без сети."""

import asyncio
import os
import sys
import tempfile
import time
from datetime import datetime, timezone
from types import SimpleNamespace as NS

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))
sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))

from aiogram import Bot, Dispatcher  # noqa: E402
from aiogram.client.session.base import BaseSession  # noqa: E402
from aiogram.types import CallbackQuery, Chat, Message, MessageEntity, Update, User  # noqa: E402

from app import bot as bot_mod  # noqa: E402
from app.watch_bot import build_watch_router, start_watch  # noqa: E402
from test_watch import INFERAFT, INFERAFT_2, TZ, Fake, drain, setup, world  # noqa: E402


class Net(BaseSession):
    """Вместо Telegram Bot API: запоминает, что бот отправил и удалил."""

    def __init__(self):
        super().__init__()
        self.sent, self.deleted, self.n = [], [], 1000

    async def make_request(self, bot, method, timeout=None):
        name = type(method).__name__
        if name == "SendMessage":
            self.n += 1
            self.sent.append(method)
            return Message(message_id=self.n, date=datetime.now(timezone.utc),
                           chat=Chat(id=42, type="private"), text=method.text).as_(bot)
        if name == "DeleteMessage":
            self.deleted.append(method.message_id)
        return True

    async def stream_content(self, *a, **kw):
        yield b""

    async def close(self):
        pass


class Phone:
    """Телефон Алоны: пишет боту и жмёт кнопки."""

    def __init__(self, dp, uid=42):
        self.net, self.dp, self.uid, self.n = Net(), dp, uid, 0
        self.bot = Bot("1:x", session=self.net)

    async def _feed(self, **kw):
        before = len(self.net.sent)
        await self.dp.feed_update(self.bot, Update(update_id=self.n, **kw))
        return "\n".join(m.text for m in self.net.sent[before:])

    def _msg(self, **kw):
        self.n += 1
        return Message(message_id=self.n, date=datetime.now(timezone.utc), chat=Chat(id=42, type="private"),
                       from_user=User(id=self.uid, is_bot=False, first_name="A"), **kw)

    async def say(self, text, **kw):
        return await self._feed(message=self._msg(text=text, **kw))

    async def forward(self, caption, **kw):
        return await self._feed(message=self._msg(caption=caption, **kw))

    async def press(self, data):
        return await self._feed(callback_query=CallbackQuery(
            id="1", from_user=User(id=self.uid, is_bot=False, first_name="A"),
            chat_instance="1", data=data, message=self._msg(text="x")))


def test_dialog():
    async def go(d):
        tg = Fake(world())
        db, w, _ = await setup(d, tg)
        main_codes = []

        async def main_send_code(phone):
            main_codes.append(phone)
        collector = NS(ready=False, entities={}, login_send_code=main_send_code)
        dp = Dispatcher(ctx=NS(db=db, collector=collector, tz=TZ))
        dp.include_router(build_watch_router([42], w, TZ))
        dp.include_router(bot_mod.build_router([42]))
        a = Phone(dp)

        assert await Phone(dp, uid=7).say("/watch") == ""  # посторонним бот не отвечает
        assert "не подключён" in await a.say("/watch")
        assert "Сверять пока не с чем" in await a.say("/who Inferaft")
        assert "Добавил: @forklog, @retro" in await a.say("/watch_add @forklog\n@retro")

        # вход: номер и код уходят отдельному аккаунту и удаляются из чата
        await a.say("/login")
        assert "отдельного аккаунта" in await a.say("/watch_login")
        assert "Код пришёл" in await a.say("+380501234567")
        phone_id = a.n
        assert "подключён" in await a.say("1 2 3 4 5")
        assert a.net.deleted == [phone_id, a.n] and main_codes == [] and w.ready

        # основной /login после этого работает как раньше
        await a.say("/watch_del")
        assert "Отправь номер" in await a.say("/login")
        await a.say("+380500000000")
        assert main_codes == ["+380500000000"]
        bot_mod.LOGIN.clear()

        await drain(w)
        st = await a.say("/watch")
        assert "#1 Forklog" in st and "сразу" in st and "последний пост" in st, st
        r = await a.say("/who inferaft.com")
        assert "Retro" in r and "https://t.me/retro/5" in r and "«Нашли халявные" in r, r
        # кнопка «Кто писал» и пересланный пост с подписью к картинке
        await a.press("w:who")
        assert "https://t.me/retro/5" in await a.forward(INFERAFT)
        await a.press("w:who")
        hidden = [MessageEntity(type="text_link", offset=0, length=5, url="https://nowhere.example/x")]
        r = await a.forward("Совсем другая история про космос", caption_entities=hidden)
        assert "Не нашёл среди проверенных каналов: 2" in r, r
        r = await a.say("/who", reply_to_message=a._msg(text=INFERAFT_2))
        assert "почти тот же текст" in r, r
        assert "проверено каналов: 2 из 2" in await a.press("w:hist")
        assert "Убрал: Retro" in await a.say("/watch_del #2")
        assert "Нет в списке" in await a.say("/watch_del @retro")
        # обычный текст без ожидания уходит основному роутеру и ничего не ломает
        assert await a.say("привет") == ""
        assert "отключён" in await a.say("/watch_logout")
        await db.close()

    with tempfile.TemporaryDirectory() as d:
        asyncio.run(go(d))


def test_start_never_breaks_bot():
    async def go(d):
        db, w, _ = await setup(d, Fake(world()))
        bot = Bot("1:x", session=Net())
        dp = Dispatcher()
        watch = await start_watch(w.cfg, db, NS(entities={}), bot, dp)
        assert watch and len(dp.sub_routers) == 1
        await asyncio.sleep(0.05)
        await watch.stop()
        assert await start_watch(w.cfg, NS(conn=None), NS(entities={}), bot, dp) is None
        await db.close()

    with tempfile.TemporaryDirectory() as d:
        asyncio.run(go(d))


if __name__ == "__main__":
    test_dialog()
    test_start_never_breaks_bot()
    print("ok", time.strftime("%H:%M"))
