"""Доступ только по Telegram ID. Чужим бот просто не отвечает."""
import logging
from typing import Any, Awaitable, Callable

from aiogram import BaseMiddleware
from aiogram.types import CallbackQuery, TelegramObject, User

log = logging.getLogger(__name__)


class AdminOnly(BaseMiddleware):
    def __init__(self, admin_ids: frozenset[int]):
        self.admin_ids = admin_ids

    async def __call__(
        self,
        handler: Callable[[TelegramObject, dict[str, Any]], Awaitable[Any]],
        event: TelegramObject,
        data: dict[str, Any],
    ) -> Any:
        user: User | None = data.get("event_from_user")
        if user is None or user.id not in self.admin_ids:
            log.warning(
                "Чужой доступ: id=%s username=%s",
                getattr(user, "id", None),
                getattr(user, "username", None),
            )
            if isinstance(event, CallbackQuery):
                await event.answer()
            return None  # молчим
        return await handler(event, data)
