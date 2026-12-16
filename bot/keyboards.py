"""Все кнопки бота."""
from aiogram.types import InlineKeyboardButton as B
from aiogram.types import InlineKeyboardMarkup

from .devices import title


def kb(*rows: list[B]) -> InlineKeyboardMarkup:
    return InlineKeyboardMarkup(inline_keyboard=list(rows))


def grid(buttons: list[B], per_row: int = 3) -> list[list[B]]:
    return [buttons[i:i + per_row] for i in range(0, len(buttons), per_row)]


def main_menu() -> InlineKeyboardMarkup:
    return kb(
        [B(text="➕ Создать клиента", callback_data="nc:start")],
        [B(text="👥 Кто подключён", callback_data="online"),
         B(text="📋 Клиенты", callback_data="clients")],
        [B(text="🖥 Статус сервера", callback_data="status"),
         B(text="🔁 Перезапуск Xray", callback_data="restart?")],
        [B(text="🛡 Проверка лимита устройств", callback_data="ipcheck")],
        [B(text="📢 Объявление в Happ", callback_data="ann"),
         B(text="🚨 Тревоги", callback_data="al")],
    )


def back(to: str = "menu", text: str = "⬅️ Назад") -> list[B]:
    return [B(text=text, callback_data=to)]


def client_menu(rid: int, enabled: bool) -> InlineKeyboardMarkup:
    return kb(
        [B(text="🔗 Ссылка", callback_data=f"link:{rid}"),
         B(text="📷 QR", callback_data=f"qr:{rid}"),
         B(text="🔐 Happ", callback_data=f"happ:{rid}")],
        [B(text="⏳ Срок ±", callback_data=f"ext:{rid}"),
         B(text="📦 Трафик ±", callback_data=f"add:{rid}"),
         B(text="📱 Устройства", callback_data=f"dev:{rid}")],
        [B(text="✏️ Переименовать", callback_data=f"ren:{rid}"),
         B(text="📝 Заметка", callback_data=f"note:{rid}")],
        [B(text="🔄 Сменить UUID", callback_data=f"uuid?:{rid}"),
         B(text="♻️ Сброс трафика", callback_data=f"rst?:{rid}")],
        [B(text="⏸ Выключить" if enabled else "▶️ Включить", callback_data=f"tog?:{rid}"),
         B(text="🗑 Удалить", callback_data=f"del?:{rid}")],
        back("clients"),
    )


def term_menu(rid: int) -> InlineKeyboardMarkup:
    plus = [("+7 дней", 7), ("+1 месяц", 30), ("+3 месяца", 90)]
    minus = [("−1 день", -1), ("−7 дней", -7), ("−1 месяц", -30)]
    return kb(
        [B(text=t, callback_data=f"ext!:{rid}:{d}") for t, d in plus],
        [B(text=t, callback_data=f"ext!:{rid}:{d}") for t, d in minus],
        [B(text="✏️ Своё", callback_data=f"extc:{rid}")],
        back(f"c:{rid}"),
    )


def traffic_menu(rid: int) -> InlineKeyboardMarkup:
    return kb(
        [B(text=f"+{g} ГБ", callback_data=f"add!:{rid}:{g}") for g in (10, 50, 100)],
        [B(text=f"−{g} ГБ", callback_data=f"add!:{rid}:-{g}") for g in (10, 20, 50)],
        [B(text="✏️ Своё", callback_data=f"addc:{rid}")],
        back(f"c:{rid}"),
    )


def devices_menu(rid: int, current: int, devs: list[dict]) -> InlineKeyboardMarkup:
    def btn(n: int, text: str) -> B:
        return B(text=("✅ " if n == current else "") + text, callback_data=f"dev!:{rid}:{n}")
    dev_btns = [B(text=f"{'🚫' if d.get('blocked') else '⚙️'} {title(d, html_ok=False)}"
                       f" · {str(d.get('fingerprint') or d['id'])[:4]}"[:60],
                  callback_data=f"hw:{rid}:{d['id']}") for d in devs[:10]]
    return kb(
        *grid(dev_btns, 2),
        [btn(n, str(n)) for n in (1, 2, 3, 5)],
        [btn(0, "♾ Без лимита")],
        [B(text="🛡 Проверка лимита", callback_data="ipcheck")],
        back(f"c:{rid}"),
    )


def hwid_menu(rid: int, hid: int, blocked: bool) -> InlineKeyboardMarkup:
    if blocked:
        rows = [[B(text="✅ Разблокировать", callback_data=f"hwu!:{rid}:{hid}")]]
    else:
        rows = [[B(text="🚫 Отключить (запрет + новый ключ)", callback_data=f"hwb!:{rid}:{hid}:1")],
                [B(text="🚫 Только запретить подписку", callback_data=f"hwb!:{rid}:{hid}:0")]]
    return kb(*rows, back(f"dev:{rid}"))


def confirm(action: str, key: str = "", cancel_to: str = "menu") -> InlineKeyboardMarkup:
    data = f"{action}!:{key}" if key else f"{action}!"
    return kb([B(text="✅ Да", callback_data=data), B(text="❌ Нет", callback_data=cancel_to)])
