"""Точка входа: python main.py"""
import asyncio
import html
import logging

from aiogram import Bot, Dispatcher
from aiogram.client.default import DefaultBotProperties
from aiogram.types import ErrorEvent

from bot.auth import AdminOnly
from bot.config import load_config
from bot.handlers import router
from bot.monitor import Monitor
from bot.monitor import router as monitor_router
from bot.wizard import router as wizard_router
from bot.xui import XUI

logging.basicConfig(level=logging.INFO, format="%(asctime)s %(levelname)s %(name)s: %(message)s")
log = logging.getLogger("xui-bot")


async def main() -> None:
    cfg = load_config()
    bot = Bot(cfg.bot_token, default=DefaultBotProperties(parse_mode="HTML"))
    xui = XUI(cfg.xui_url, cfg.xui_api_token, cfg.xui_verify_ssl)

    monitor = Monitor(bot, xui, cfg)
    dp = Dispatcher(xui=xui, cfg=cfg, monitor=monitor)

    guard = AdminOnly(cfg.admin_ids)
    dp.message.outer_middleware(guard)
    dp.callback_query.outer_middleware(guard)
    dp.include_router(wizard_router)
    dp.include_router(router)
    dp.include_router(monitor_router)

    @dp.errors()
    async def on_error(event: ErrorEvent) -> None:
        log.exception("Ошибка: %s", event.exception)
        cb = event.update.callback_query
        if cb:
            try:
                await cb.answer(f"⚠️ {event.exception}"[:200], show_alert=True)
            except Exception:
                pass
        elif event.update.message:  # ошибка после ввода текста — иначе бот просто промолчит
            try:
                await event.update.message.answer(f"⚠️ {html.escape(str(event.exception))}"[:1000])
            except Exception:
                pass

    log.info("Бот запущен. Админы: %s", ", ".join(map(str, cfg.admin_ids)))
    monitor.start()  # 🚨 тревоги: проверка раз в 5 минут
    try:
        await dp.start_polling(bot)
    finally:
        if monitor.task:
            monitor.task.cancel()
        monitor.save()
        await xui.close()
        await bot.session.close()


if __name__ == "__main__":
    asyncio.run(main())
