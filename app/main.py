import asyncio
import logging
from datetime import datetime, timedelta

from aiogram import Bot, Dispatcher
from aiogram.types import BotCommand

from . import approvals, config
from .bot import build_router, send_long
from .collector import Collector
from .db import DB
from .llm import LLM
from .mcp_store import Store, store_path
from .periods import parse_period
from .service import Ctx, build_ideas, build_summary

log = logging.getLogger("main")


async def periodic_sync(ctx: Ctx):
    # Первый запуск: заберёт всю историю каналов, это может занять время.
    while True:
        if not ctx.collector.ready:
            await asyncio.sleep(30)
            continue
        try:
            n = await ctx.collector.sync_all()
            await ctx.collector.refresh_recent()
            log.info("синк: новых постов %s", n)
        except Exception:
            log.exception("периодический синк упал")
        await asyncio.sleep(ctx.cfg.sync_minutes * 60)


async def daily_digest(ctx: Ctx, bot: Bot):
    hour = ctx.cfg.daily_hour
    if hour < 0:
        return
    while True:
        now = datetime.now(ctx.tz)
        nxt = now.replace(hour=hour, minute=0, second=0, microsecond=0)
        if nxt <= now:
            nxt += timedelta(days=1)
        await asyncio.sleep((nxt - now).total_seconds())
        if not ctx.collector.ready:
            continue
        try:
            await ctx.collector.sync_all()
            await ctx.collector.refresh_recent()
            start, end, label = parse_period("вчера", ctx.tz)
            text = await build_summary(ctx, start, end, label)
            text += "\n\n" + await build_ideas(ctx)
            for admin in ctx.cfg.admin_ids:
                await send_long(bot, admin, text)
        except Exception:
            log.exception("утренняя сводка упала")


async def main():
    logging.basicConfig(
        level=logging.INFO, format="%(asctime)s %(levelname)s %(name)s: %(message)s"
    )
    cfg = config.load()
    db = await DB.open(cfg.db_path)
    collector = Collector(cfg, db)
    connected = await collector.start()
    ctx = Ctx(cfg=cfg, db=db, collector=collector, llm=LLM(cfg.anthropic_key, cfg.model))

    bot = Bot(cfg.bot_token)
    dp = Dispatcher(ctx=ctx)
    dp.include_router(build_router(cfg.admin_ids))
    # Связка с MCP не должна ронять бота, если её хранилище недоступно.
    store = None
    try:
        store = await Store.open(store_path(cfg.db_path))
        dp.include_router(approvals.build_router(cfg.admin_ids, store))
    except Exception:
        log.exception("MCP-хранилище недоступно, работаю без него")
    await bot.set_my_commands(
        [
            BotCommand(command="login", description="Подключить аккаунт"),
            BotCommand(command="summary", description="Сводка за период"),
            BotCommand(command="ideas", description="Идеи постов на завтра"),
            BotCommand(command="sync", description="Подтянуть новые посты"),
            BotCommand(command="channels", description="Подключённые каналы"),
            BotCommand(command="mcp_connect", description="Разрешить подключение Claude"),
            BotCommand(command="mcp_revoke", description="Отозвать доступы Claude"),
        ]
    )

    if not connected:
        for admin in cfg.admin_ids:
            try:
                await bot.send_message(
                    admin, "Бот запущен. Подключи Telegram-аккаунт для чтения каналов: /login"
                )
            except Exception:
                log.warning("не смог написать админу %s (он ещё не нажал /start?)", admin)

    tasks = [
        asyncio.create_task(periodic_sync(ctx)),
        asyncio.create_task(daily_digest(ctx, bot)),
    ]
    if store:
        tasks.append(asyncio.create_task(approvals.watch(ctx, bot, store)))
    try:
        await dp.start_polling(bot)
    finally:
        for t in tasks:
            t.cancel()
        await collector.stop()
        await db.close()
        if store:
            await store.close()


if __name__ == "__main__":
    asyncio.run(main())
