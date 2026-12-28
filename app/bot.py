import logging
from datetime import datetime

from aiogram import Bot, F, Router
from aiogram.filters import Command, CommandObject
from aiogram.types import (
    CallbackQuery,
    InlineKeyboardButton,
    InlineKeyboardMarkup,
    LinkPreviewOptions,
    Message,
)

from .periods import parse_period
from .service import Ctx, build_ideas, build_post, build_summary, split_filter

log = logging.getLogger("bot")

HELP = (
    "Актуал — сводки по твоим каналам и идеи постов.\n\n"
    "/login — подключить Telegram-аккаунт (один раз)\n"
    "/summary [период] [@канал] — сводка. Периоды: today, вчера, 7d, 2w, 1m, "
    "или даты: 2026-12-01 2026-12-14\n"
    "/ideas [@канал] [пожелание] — что писать завтра\n"
    "/post [@канал] тема и факты — готовый пост в твоём стиле\n"
    "/sync — подтянуть новые посты сейчас\n"
    "/channels — подключённые каналы\n"
    "/mcp_connect — разрешить подключение Claude (10 минут)\n"
    "/mcp_revoke — отозвать доступы Claude\n\n"
    "Фильтр по каналу: @часть_названия или юзернейма."
)

KB = InlineKeyboardMarkup(
    inline_keyboard=[
        [
            InlineKeyboardButton(text="Сегодня", callback_data="sum:today"),
            InlineKeyboardButton(text="Вчера", callback_data="sum:вчера"),
            InlineKeyboardButton(text="7 дней", callback_data="sum:7d"),
            InlineKeyboardButton(text="30 дней", callback_data="sum:30d"),
        ],
        [
            InlineKeyboardButton(text="💡 Идеи на завтра", callback_data="ideas"),
            InlineKeyboardButton(text="🔄 Синк", callback_data="sync"),
        ],
    ]
)

NO_PREVIEW = LinkPreviewOptions(is_disabled=True)

# admin_id -> {"step": "phone" | "code" | "password"}
LOGIN: dict[int, dict] = {}

NOT_READY = "Сначала подключи аккаунт: /login"


async def send_long(bot: Bot, chat_id: int, text: str, markup=None):
    chunks, cur = [], ""
    for line in text.split("\n"):
        while len(line) > 4000:
            if cur:
                chunks.append(cur)
                cur = ""
            chunks.append(line[:4000])
            line = line[4000:]
        if len(cur) + len(line) + 1 > 4000:
            chunks.append(cur)
            cur = ""
        cur += line + "\n"
    if cur.strip():
        chunks.append(cur)
    for i, ch in enumerate(chunks):
        await bot.send_message(
            chat_id,
            ch.rstrip(),
            link_preview_options=NO_PREVIEW,
            reply_markup=markup if i == len(chunks) - 1 else None,
        )


async def _run(msg: Message, work, wait_text: str):
    wait = await msg.answer(wait_text)
    try:
        text = await work()
    except ValueError as e:
        text = str(e)
    except Exception as e:
        log.exception("ошибка")
        text = f"Ошибка: {e}"
    try:
        await wait.delete()
    except Exception:
        pass
    await send_long(msg.bot, msg.chat.id, text, KB)


async def run_summary(msg: Message, ctx: Ctx, args: str | None):
    if not ctx.collector.ready:
        await msg.answer(NOT_READY)
        return
    filt, rest = split_filter(args)
    start, end, label = parse_period(rest, ctx.tz)  # ValueError покажем пользователю
    await _run(msg, lambda: build_summary(ctx, start, end, label, filt), "⏳ Собираю сводку…")


async def run_ideas(msg: Message, ctx: Ctx, args: str | None):
    if not ctx.collector.ready:
        await msg.answer(NOT_READY)
        return
    filt, focus = split_filter(args)
    await _run(msg, lambda: build_ideas(ctx, filt, focus or None), "⏳ Думаю над идеями…")


async def run_sync(msg: Message, ctx: Ctx):
    if not ctx.collector.ready:
        await msg.answer(NOT_READY)
        return

    async def work():
        n = await ctx.collector.sync_all()
        await ctx.collector.refresh_recent()
        return f"✅ Готово. Новых постов: {n}"

    await _run(msg, work, "⏳ Синхронизирую…")


def build_router(admin_ids: list[int]) -> Router:
    router = Router()
    router.message.filter(F.from_user.id.in_(set(admin_ids)))
    router.callback_query.filter(F.from_user.id.in_(set(admin_ids)))

    @router.message(Command("start", "help"))
    async def start(m: Message):
        await m.answer(HELP, reply_markup=KB)

    @router.message(Command("summary"))
    async def summary(m: Message, command: CommandObject, ctx: Ctx):
        try:
            await run_summary(m, ctx, command.args)
        except ValueError as e:
            await m.answer(str(e))

    @router.message(Command("ideas"))
    async def ideas(m: Message, command: CommandObject, ctx: Ctx):
        await run_ideas(m, ctx, command.args)

    @router.message(Command("post"))
    async def post(m: Message, command: CommandObject, ctx: Ctx):
        if not ctx.collector.ready:
            await m.answer(NOT_READY)
            return
        filt, topic = split_filter(command.args)
        if not topic:
            await m.answer("Пример: /post @канал тема, факты и ссылка")
            return
        await _run(m, lambda: build_post(ctx, filt, topic), "⏳ Пишу пост…")

    @router.message(Command("sync"))
    async def sync(m: Message, ctx: Ctx):
        await run_sync(m, ctx)

    @router.message(Command("channels"))
    async def channels(m: Message, ctx: Ctx):
        rows = await ctx.db.channels()
        lines = []
        for r in rows:
            last = (
                datetime.fromtimestamp(r["last"], ctx.tz).strftime("%d.%m.%Y %H:%M")
                if r["last"]
                else "—"
            )
            lines.append(f"• {r['title']} (@{r['username'] or r['id']}): {r['n']} постов, последний {last}")
        await m.answer("\n".join(lines) or "Каналов нет")

    @router.callback_query(F.data.startswith("sum:"))
    async def cb_sum(c: CallbackQuery, ctx: Ctx):
        await c.answer()
        await run_summary(c.message, ctx, c.data[4:])

    @router.callback_query(F.data == "ideas")
    async def cb_ideas(c: CallbackQuery, ctx: Ctx):
        await c.answer()
        await run_ideas(c.message, ctx, None)

    @router.callback_query(F.data == "sync")
    async def cb_sync(c: CallbackQuery, ctx: Ctx):
        await c.answer()
        await run_sync(c.message, ctx)

    @router.message(Command("login"))
    async def login(m: Message, ctx: Ctx):
        if ctx.collector.ready:
            await m.answer("Аккаунт уже подключён ✅ Каналы: /channels")
            return
        LOGIN[m.from_user.id] = {"step": "phone"}
        await m.answer(
            "Отправь номер телефона аккаунта, который читает каналы "
            "(тот, где ты админ или подписчик), в формате +380XXXXXXXXX.\n"
            "Сообщения с номером, кодом и паролем я сразу удаляю."
        )

    @router.message(F.text & ~F.text.startswith("/"))
    async def login_flow(m: Message, ctx: Ctx):
        st = LOGIN.get(m.from_user.id)
        if not st:
            return
        text = m.text.strip()
        try:
            if st["step"] == "phone":
                await ctx.collector.login_send_code(text)
                st["step"] = "code"
                await m.answer(
                    "Код отправлен в Telegram (чат «Telegram»). Пришли его с пробелами "
                    "между цифрами, например: 1 2 3 4 5 — иначе Telegram отзовёт код."
                )
            elif st["step"] == "code":
                if await ctx.collector.login_code(text):
                    LOGIN.pop(m.from_user.id, None)
                    await _logged_in(m, ctx)
                else:
                    st["step"] = "password"
                    await m.answer("Включён облачный пароль (2FA). Пришли его.")
            else:
                await ctx.collector.login_password(text)
                LOGIN.pop(m.from_user.id, None)
                await _logged_in(m, ctx)
        except Exception as e:
            log.exception("ошибка входа")
            LOGIN.pop(m.from_user.id, None)
            await m.answer(f"Не вышло: {e}\nНачни заново: /login")
        finally:
            try:
                await m.delete()
            except Exception:
                pass

    async def _logged_in(m: Message, ctx: Ctx):
        names = ", ".join(
            getattr(e, "title", str(e.id)) for e in ctx.collector.entities.values()
        )
        extra = ""
        if ctx.collector.failed:
            extra = "\n⚠️ Не нашёл: " + ", ".join(ctx.collector.failed)
        await m.answer(
            f"✅ Подключено. Каналы: {names or 'нет'}.{extra}\n"
            "Первая выгрузка истории началась сама, на больших каналах это несколько минут. "
            "Прогресс: /channels",
            reply_markup=KB,
        )

    return router
