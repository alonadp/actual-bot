"""Сторона бота: подтверждение черновиков и входов Claude кнопками."""

import asyncio
import logging
import time

from aiogram import Bot, F, Router
from aiogram.exceptions import TelegramBadRequest, TelegramForbiddenError
from aiogram.filters import Command
from aiogram.types import (
    CallbackQuery, InlineKeyboardButton, InlineKeyboardMarkup, LinkPreviewOptions, Message,
)

from .mcp_store import Store

log = logging.getLogger("approvals")
NO_PREVIEW = LinkPreviewOptions(is_disabled=True)


def _kb(*rows) -> InlineKeyboardMarkup:
    return InlineKeyboardMarkup(inline_keyboard=[
        [InlineKeyboardButton(text=t, callback_data=d) for t, d in row] for row in rows])


async def notify_pending(ctx, bot: Bot, store: Store):
    """Один проход: прислать владельцу новые черновики и запросы на вход."""
    channels = {c["id"]: c for c in await ctx.db.channels()}
    for d in await store.all(
        "SELECT * FROM drafts WHERE status='pending' AND notified_version IS NULL"
    ):
        title = channels.get(d["channel_id"], {}).get("title", d["channel_id"])
        sent = False
        for admin in ctx.cfg.admin_ids:
            try:
                # превью ровно в том виде, в каком уйдёт в канал
                await bot.send_message(admin, d["text"], parse_mode=None)
                await bot.send_message(
                    admin, f"☝️ Черновик №{d['id']} от Claude → «{title}». Публиковать?",
                    reply_markup=_kb([("✅ Опубликовать", f"dr:{d['id']}:{d['version']}:ok"),
                                      ("✖️ Отклонить", f"dr:{d['id']}:{d['version']}:no")]))
                sent = True
            except Exception:
                log.exception("не смог отправить черновик админу %s", admin)
        if sent:
            await store.run("UPDATE drafts SET notified_version=? WHERE id=? AND version=?",
                            d["version"], d["id"], d["version"])

    for r in await store.all(
        "SELECT * FROM oauth_requests WHERE status='new' AND expires_at>?", int(time.time())
    ):
        await store.run("UPDATE oauth_requests SET status='sent' WHERE nonce=?", r["nonce"])
        for admin in ctx.cfg.admin_ids:
            await bot.send_message(
                admin,
                f"🔐 Запрос на подключение Claude. Код: {r['user_code']}\n"
                "Подтверждай, только если сама сейчас подключаешь и код на странице тот же.",
                reply_markup=_kb([("Чтение + черновики", f"oa:{r['nonce']}:rw")],
                                 [("Только чтение", f"oa:{r['nonce']}:ro")],
                                 [("Отклонить", f"oa:{r['nonce']}:no")]))


async def publish(ctx, bot: Bot, store: Store, draft_id: int, version: int) -> str:
    """Единственное место публикации. Вызывается только из кнопки админа."""
    if not await store.run(
        "UPDATE drafts SET status='sending', updated_at=? "
        "WHERE id=? AND version=? AND status='pending'", int(time.time()), draft_id, version
    ):
        return "Уже обработано или черновик изменён"
    d = await store.one("SELECT * FROM drafts WHERE id=?", draft_id)

    async def finish(status: str, result: str):
        await store.run("UPDATE drafts SET status=?, result=? WHERE id=?", status, result, draft_id)

    ch = next((c for c in await ctx.db.channels() if c["id"] == d["channel_id"]), None)
    if not ch:
        await finish("failed", "канал не найден")
        return "Канал не найден"
    chat = "@" + ch["username"] if ch["username"] else int(f"-100{ch['id']}")
    try:
        msg = await bot.send_message(chat, d["text"], parse_mode=None)
    except (TelegramBadRequest, TelegramForbiddenError) as e:
        await finish("pending", str(e))
        return "Не опубликовано: добавь бота админом канала с правом постить и нажми ещё раз"
    except Exception as e:
        log.exception("публикация черновика %s", draft_id)
        await finish("failed", type(e).__name__)
        return "Связь оборвалась. Проверь канал вручную: пост мог выйти"
    link = (f"https://t.me/{ch['username']}/{msg.message_id}" if ch["username"]
            else f"https://t.me/c/{ch['id']}/{msg.message_id}")
    await finish("published", link)
    return f"✅ Опубликовано: {link}"


async def decide_auth(store: Store, nonce: str, choice: str) -> str:
    scopes = {"rw": "read write", "ro": "read"}.get(choice)
    n = await store.run(
        "UPDATE oauth_requests SET status=?, scopes=? "
        "WHERE nonce=? AND status='sent' AND expires_at>?",
        "approved" if scopes else "denied", scopes, nonce, int(time.time()))
    if not n:
        return "Запрос устарел"
    await store.set_meta("pairing_until", "0")  # одно подключение на окно
    return "✅ Доступ выдан" if scopes else "Отклонено"


async def watch(ctx, bot: Bot, store: Store):
    # после перезапуска незавершённую отправку не повторяем, чтобы не задублировать
    await store.run("UPDATE drafts SET status='failed', result='перезапуск во время отправки' "
                    "WHERE status='sending'")
    while True:
        try:
            await store.set_meta("bot_heartbeat", str(int(time.time())))
            await store.set_meta("collector_ready", "1" if ctx.collector.ready else "0")
            await notify_pending(ctx, bot, store)
        except Exception:
            log.exception("проверка очереди MCP")
        await asyncio.sleep(3)


def build_router(admin_ids: list[int], store: Store) -> Router:
    router = Router()
    router.message.filter(F.from_user.id.in_(set(admin_ids)))
    router.callback_query.filter(F.from_user.id.in_(set(admin_ids)))

    @router.message(Command("mcp_connect"))
    async def mcp_connect(m: Message):
        await store.set_meta("pairing_until", str(int(time.time()) + 600))
        await m.answer("Окно подключения открыто на 10 минут. Теперь нажми Connect в Claude.")

    @router.message(Command("mcp_revoke"))
    async def mcp_revoke(m: Message):
        await store.revoke_all()
        await m.answer("Все доступы Claude отозваны.")

    async def done(c: CallbackQuery, text: str, keep: bool = False):
        await c.answer()
        if not keep:
            try:
                await c.message.edit_reply_markup(reply_markup=None)
            except Exception:
                pass
        await c.message.answer(text, link_preview_options=NO_PREVIEW)

    @router.callback_query(F.data.startswith("dr:"))
    async def draft_button(c: CallbackQuery, ctx, bot: Bot):
        _, did, ver, action = c.data.split(":")
        if action == "ok":
            text = await publish(ctx, bot, store, int(did), int(ver))
            await done(c, text, keep=text.startswith("Не опубликовано"))
        else:
            n = await store.run(
                "UPDATE drafts SET status='rejected' WHERE id=? AND version=? AND status='pending'",
                int(did), int(ver))
            await done(c, "Отклонено" if n else "Уже обработано или черновик изменён")

    @router.callback_query(F.data.startswith("oa:"))
    async def auth_button(c: CallbackQuery):
        _, nonce, choice = c.data.split(":")
        await done(c, await decide_auth(store, nonce, choice))

    return router
