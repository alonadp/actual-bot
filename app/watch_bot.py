"""Команды чтения чужих каналов: /watch, /watch_add, /watch_del, /who, /watch_login, /watch_logout."""

import asyncio
import logging
import time
from datetime import datetime

from aiogram import Bot, F, Router
from aiogram.dispatcher.event.bases import SkipHandler
from aiogram.filters import Command, CommandObject
from aiogram.types import (
    CallbackQuery,
    InlineKeyboardButton,
    InlineKeyboardMarkup,
    LinkPreviewOptions,
    Message,
)

from .bot import LOGIN, send_long
from .watch import POLL, Watcher, post_link, ref_title
from .watch_match import Match, Query

log = logging.getLogger("watch_bot")

HELP = (
    "Чтение чужих каналов.\n\n"
    "/who тема, ссылка или текст — кто из каналов уже писал и когда. "
    "Можно ответить командой /who на пересланный пост\n"
    "/watch — список каналов и состояние\n"
    "/watch_add @канал @канал — добавить\n"
    "/watch_del @канал — убрать\n"
    "/watch_login — подключить отдельный аккаунт\n"
    "/watch_logout — отключить его"
)
NO_PREVIEW = LinkPreviewOptions(is_disabled=True)
SHOW = 8
STATE_TTL = 900
KIND = {
    "link": "🔴 та же ссылка",
    "text": "🔴 почти тот же текст",
    "topic": "🟡 похоже на тему",
    "site": "⚪ другая страница того же сайта",
}
KB = InlineKeyboardMarkup(inline_keyboard=[
    [InlineKeyboardButton(text="🔎 Кто писал", callback_data="w:who"),
     InlineKeyboardButton(text="➕ Добавить", callback_data="w:add")],
    [InlineKeyboardButton(text="🗑 Убрать", callback_data="w:del"),
     InlineKeyboardButton(text="🔄 Обновить", callback_data="w:list")],
])
KB_HISTORY = InlineKeyboardMarkup(inline_keyboard=[
    [InlineKeyboardButton(text="🕰 Искать во всей истории", callback_data="w:hist")],
])
ASK = {
    "who": "Пришли тему, ссылку или текст поста. Можно переслать сам пост.",
    "add": "Пришли каналы через пробел или с новой строки: @канал или ссылка t.me.",
    "del": "Пришли @канал или его номер из списка, например #3.",
}


def lag_text(sec: int) -> str:
    return f"{sec} сек" if sec < 90 else f"{round(sec / 60)} мин"


def fmt_status(st: dict, tz) -> str:
    def when(ts, fmt="%d.%m %H:%M"):
        return datetime.fromtimestamp(ts, tz).strftime(fmt)

    chans = st["channels"]
    lines = ["👀 Чужие каналы", ""]
    lines.append("Аккаунт: подключён ✅" if st["ready"] else "Аккаунт: не подключён, нужен /watch_login")
    if st["pause_until"]:
        lines.append(f"⏸ Telegram попросил подождать до {when(st['pause_until'])}")
    if st["open_until"]:
        lines.append(f"⏸ Новые каналы открою после {when(st['open_until'])}, так просит Telegram")
    if st["lag"] is not None:
        lines.append(f"Задержка за сутки: обычно {lag_text(st['lag'])} (постов: {st['fresh']})")
    if st["n"]:
        lines.append(f"В сверке постов: {st['n']}, самый ранний от {when(st['first'], '%d.%m.%Y')}")
    lines.append("")
    if not chans:
        lines.append("Каналов пока нет. Добавить: /watch_add @канал")
    for c in chans:
        name = f"@{c['username']}" if c["username"] else ""
        mode = {
            "live": "сразу", "poll": f"раз в {POLL // 60} мин, подписка в очереди",
            "new": "в очереди", "wait": c["error"], "bad": f"⚠️ {c['error']}",
        }[c["status"]]
        last = f", последний пост {when(c['last'])}" if c["last"] else ""
        title = ref_title(c)
        head = f"#{c['id']} {title}" + (f" {name}" if name and name.lower() != title.lower() else "")
        lines.append(f"{head}: {mode}{last}")
    return "\n".join(lines)


def fmt_matches(matches: list[Match], total: int, chans: dict, tz) -> str:
    n = len({m.channel_id for m in matches})
    first = min([m for m in matches if m.kind != "site"] or matches, key=lambda m: m.date)
    lines = [f"🔎 Нашёл постов: {total}, каналов в списке ниже: {n}."]
    if n > 1:
        lines.append(f"Раньше всех из них: {ref_title(chans[first.channel_id])}.")
    lines.append("")
    for m in matches:
        ch = chans[m.channel_id]
        dt = datetime.fromtimestamp(m.date, tz).strftime("%d.%m.%Y %H:%M")
        lines.append(f"{KIND[m.kind]} · {ref_title(ch)} · {dt}")
        if m.extra.get("line"):
            lines.append(f"«{m.extra['line']}»")
        lines += [post_link(ch, m.msg_id), ""]
    if total > len(matches):
        lines.append(f"Ещё совпадений: {total - len(matches)}.")
    return "\n".join(lines).rstrip()


async def answer_who(w: Watcher, q: Query, tz) -> str:
    if q.empty:
        return "Не понял запрос. Напиши хотя бы одно слово, название или ссылку."
    st = await w.status()
    chans = {c["tg_id"]: c for c in st["channels"] if c["tg_id"]}
    if not st["n"]:
        return "Сверять пока не с чем: каналов нет или посты ещё не загрузились. Состояние: /watch"
    matches = [m for m in await w.who(q) if m.channel_id in chans]
    # по одному посту от канала вперёд, чтобы один канал не занял весь ответ
    seen, first, rest = set(), [], []
    for m in matches:
        (rest if m.channel_id in seen else first).append(m)
        seen.add(m.channel_id)
    top = await w.preview((first + rest)[:SHOW])
    total = len(matches) - (min(len(matches), SHOW) - len(top))
    active = [c for c in st["channels"] if c["status"] in ("live", "poll") and c["n"]]
    skipped = len(st["channels"]) - len(active)
    if top:
        text = fmt_matches(top, total, chans, tz)
    else:
        since = datetime.fromtimestamp(st["first"], tz).strftime("%d.%m.%Y")
        text = (f"🟢 Не нашёл среди проверенных каналов: {len(active)}, посты с {since}.\n"
                "Это не значит, что тему не брал никто другой.")
    if skipped:
        text += f"\n\n⚠️ Не проверено каналов: {skipped}. Причины в /watch"
    if not st["ready"]:
        text += "\n\n⚠️ Аккаунт отключён, свежих постов в сверке нет: /watch_login"
    return text


def build_watch_router(admin_ids: list[int], w: Watcher, tz) -> Router:
    router = Router()
    router.message.filter(F.from_user.id.in_(set(admin_ids)))
    router.callback_query.filter(F.from_user.id.in_(set(admin_ids)))
    states: dict[int, tuple[str, float]] = {}   # admin_id -> (чего ждём, до какого времени)
    last_q: dict[int, Query] = {}

    def expect(uid: int, step: str):
        LOGIN.pop(uid, None)  # чтобы номер или код не забрал основной /login
        states[uid] = (step, time.time() + STATE_TTL)

    def waiting(m: Message) -> bool:
        step, until = states.get(m.from_user.id, ("", 0))
        text = m.text or m.caption
        return bool(step) and time.time() < until and bool(text) and not text.startswith("/")

    def query_of(m: Message) -> Query:
        ents = m.entities or m.caption_entities or []
        return Query.parse(m.text or m.caption or "", [e.url for e in ents if e.url])

    async def say(m: Message, text: str, kb=None):
        await send_long(m.bot, m.chat.id, text, kb)

    async def do_who(m: Message, uid: int, q: Query):
        last_q[uid] = q
        await say(m, await answer_who(w, q, tz), None if q.empty else KB_HISTORY)

    async def do_add(m: Message, raw: str):
        r = await w.add(raw)
        lines = []
        if r["added"]:
            names = ", ".join("закрытый канал" if x.startswith("+") else "@" + x for x in r["added"])
            lines.append(f"✅ Добавил: {names}. Аккаунт подпишется на них по одному, с паузами.")
        if r["known"]:
            lines.append("Уже есть в списке: " + ", ".join(r["known"]))
        if r["own"]:
            lines.append("Твои каналы бот и так читает: " + ", ".join(r["own"]))
        if r["wrong"]:
            lines.append("Не похоже на канал: " + ", ".join(r["wrong"]))
        if r["limit"]:
            lines.append("Больше 100 каналов не беру: у Telegram есть лимиты.")
        if r["added"] and not w.ready:
            lines.append("Читать начну после /watch_login.")
        await say(m, "\n".join(lines) or ASK["add"], KB)

    async def do_del(m: Message, raw: str):
        gone, missed = await w.remove(raw)
        lines = []
        if gone:
            lines.append("🗑 Убрал: " + ", ".join(gone))
        if missed:
            lines.append("Нет в списке: " + ", ".join(missed))
        await say(m, "\n".join(lines) or ASK["del"], KB)

    @router.message(Command("watch"))
    async def watch(m: Message):
        states.pop(m.from_user.id, None)
        await say(m, fmt_status(await w.status(), tz) + "\n\nКоманды: /watch_help", KB)

    @router.message(Command("watch_help"))
    async def watch_help(m: Message):
        await say(m, HELP, KB)

    @router.message(Command("watch_add"))
    async def watch_add(m: Message, command: CommandObject):
        if command.args:
            await do_add(m, command.args)
        else:
            expect(m.from_user.id, "add")
            await m.answer(ASK["add"])

    @router.message(Command("watch_del"))
    async def watch_del(m: Message, command: CommandObject):
        if command.args:
            await do_del(m, command.args)
        else:
            expect(m.from_user.id, "del")
            await m.answer(ASK["del"])

    @router.message(Command("who"))
    async def who(m: Message, command: CommandObject):
        uid = m.from_user.id
        if command.args:
            await do_who(m, uid, Query.parse(command.args, [e.url for e in m.entities or [] if e.url]))
        elif m.reply_to_message and (m.reply_to_message.text or m.reply_to_message.caption):
            await do_who(m, uid, query_of(m.reply_to_message))
        else:
            expect(uid, "who")
            await m.answer(ASK["who"])

    @router.message(Command("watch_login"))
    async def watch_login(m: Message):
        if w.ready:
            await m.answer("Аккаунт уже подключён ✅ Сменить: сначала /watch_logout")
            return
        expect(m.from_user.id, "phone")
        await m.answer(
            "Отправь номер отдельного аккаунта в формате +380XXXXXXXXX. Личный не бери: "
            "этот аккаунт будет подписываться на чужие каналы.\n"
            "Сообщения с номером, кодом и паролем я сразу удаляю."
        )

    @router.message(Command("watch_logout"))
    async def watch_logout(m: Message):
        states.pop(m.from_user.id, None)
        try:
            await w.logout()
        except Exception:
            log.exception("выход")
            await m.answer("Сессию на сервере удалил, но Telegram не ответил. "
                           "Заверши её сама: Настройки → Устройства.")
            return
        await m.answer("Аккаунт отключён. Список каналов сохранён.")

    @router.message(Command("login"))
    async def main_login(m: Message):
        states.pop(m.from_user.id, None)  # дальше команду обработает основной роутер
        raise SkipHandler

    @router.message(waiting)
    async def flow(m: Message):
        uid = m.from_user.id
        step, _ = states.pop(uid)
        text = (m.text or m.caption).strip()
        if step == "who":
            await do_who(m, uid, query_of(m))
        elif step == "add":
            await do_add(m, text)
        elif step == "del":
            await do_del(m, text)
        else:
            await login_flow(m, uid, step, text)

    async def login_flow(m: Message, uid: int, step: str, text: str):
        try:
            if step == "phone":
                await w.login_send_code(text)
                expect(uid, "code")
                await m.answer(
                    "Код пришёл в Telegram этого аккаунта, в чат «Telegram». Пришли его с пробелами "
                    "между цифрами, например: 1 2 3 4 5. Слитно Telegram может его отозвать."
                )
                return
            if step == "code" and not await w.login_code(text):
                expect(uid, "password")
                await m.answer("Включён облачный пароль. Пришли его.")
                return
            if step == "password":
                await w.login_password(text)
            n = len(await w.store.channels())
            await m.answer(
                "✅ Аккаунт для чужих каналов подключён. "
                + (f"Каналов в списке: {n}, начинаю читать. Прогресс: /watch" if n
                   else "Теперь добавь каналы: /watch_add @канал"), reply_markup=KB)
        except Exception as e:
            log.warning("вход не удался: %s", type(e).__name__)
            await m.answer(f"Не вышло: {e}\nНачни заново: /watch_login")
        finally:
            try:
                await m.delete()
            except Exception:
                pass

    @router.callback_query(F.data.startswith("w:"))
    async def button(c: CallbackQuery):
        await c.answer()
        uid, act = c.from_user.id, c.data[2:]
        if act == "list":
            await say(c.message, fmt_status(await w.status(), tz), KB)
        elif act in ASK:
            expect(uid, act)
            await c.message.answer(ASK[act])
        elif act == "hist":
            q = last_q.get(uid)
            if not q:
                await c.message.answer("Запрос уже забыт, повтори: /who")
                return
            wait = await c.message.answer("⏳ Ищу по истории каналов…")
            try:
                found, done, total, words = await w.history(q)
                chans = {x["tg_id"]: x for x in await w.store.channels() if x["tg_id"]}
                found = [f for f in found if f.channel_id in chans]
                text = (fmt_matches(found[:15], len(found), chans, tz) if found
                        else "🟢 В истории этих каналов не нашёл.")
                text += f"\n\nИскал «{words}», проверено каналов: {done} из {total}."
            except ValueError as e:
                text = str(e)
            except Exception as e:
                log.exception("поиск по истории")
                text = f"Поиск оборвался: {type(e).__name__}. Попробуй ещё раз."
            try:
                await wait.delete()
            except Exception:
                pass
            await say(c.message, text)

    return router


class Watch:
    def __init__(self, watcher: Watcher, task: asyncio.Task):
        self.watcher, self.task = watcher, task

    async def stop(self):
        self.task.cancel()
        try:
            await self.watcher.stop()
        except Exception:
            log.exception("остановка чтения каналов")


async def start_watch(cfg, db, collector, bot: Bot, dp) -> Watch | None:
    """Подключить модуль. Его сбой не должен ронять остального бота."""
    async def notify(text: str):
        for admin in cfg.admin_ids:
            await bot.send_message(admin, text, link_preview_options=NO_PREVIEW)

    try:
        watcher = Watcher(cfg, db, own_ids=lambda: collector.entities, notify=notify)
        await watcher.store.init()
        dp.include_router(build_watch_router(cfg.admin_ids, watcher, cfg.tz))
        return Watch(watcher, asyncio.create_task(watcher.run()))
    except Exception:
        log.exception("чтение чужих каналов не запустилось, остальное работает")
        return None
