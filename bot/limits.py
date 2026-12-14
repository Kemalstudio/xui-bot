"""Расчёт новых лимитов трафика и срока. Чистые функции, без Telegram и сети."""
import math
import re

DAY_MS = 86_400_000
GB = 1024 ** 3
MAX_GB = 100_000
MAX_DAYS = 3650


class LimitError(ValueError):
    """Такое изменение сделать нельзя; текст показываем админу."""


def parse_change(text: str) -> tuple[str, int] | None:
    """«80» → ("", 80), «+20» → ("+", 20), «-7» → ("-", 7). Не число → None."""
    m = re.fullmatch(r"([+\-−–]?)\s*([0-9]{1,6})", text.strip())
    if not m:
        return None
    sign = "-" if m[1] in ("-", "−", "–") else m[1]
    return sign, int(m[2])


def shift_traffic(total: int, delta_gb: int) -> int:
    """Новый лимит в байтах. total == 0 — безлимит."""
    if not total:
        raise LimitError("У клиента безлимит. Чтобы ограничить, нажми «✏️ Своё» и напиши лимит, например 80")
    new = total + delta_gb * GB
    # 0 панель понимает как безлимит, поэтому до нуля сокращать нельзя
    if new < GB:
        raise LimitError(f"Нельзя убрать {-delta_gb} ГБ: сейчас лимит всего {total / GB:g} ГБ")
    if new > MAX_GB * GB:
        raise LimitError(f"Слишком много: максимум {MAX_GB} ГБ")
    return new


def set_traffic(gb: int) -> int:
    if not 1 <= gb <= MAX_GB:
        raise LimitError(f"Лимит — от 1 до {MAX_GB} ГБ")
    return gb * GB


def shift_expiry(cur: int, days: int, now: int) -> int:
    """Новый expiryTime в мс. 0 — бессрочно, < 0 — длительность с первого подключения."""
    if abs(days) > MAX_DAYS:
        raise LimitError(f"Слишком много: максимум {MAX_DAYS} дней")
    if cur == 0:
        raise LimitError("Клиент бессрочный. Чтобы задать срок, нажми «✏️ Своё» и напиши число дней, например 30")
    if cur < 0:
        new = cur - days * DAY_MS
        if new > -DAY_MS:
            raise LimitError(f"Нельзя убрать {-days} дн.: у клиента всего {-cur // DAY_MS} дн.")
        return new
    if days > 0:
        return max(cur, now) + days * DAY_MS  # истёкший продлеваем от сегодня
    new = cur + days * DAY_MS
    if new <= now:
        left = max(0, math.ceil((cur - now) / DAY_MS))
        raise LimitError(f"Нельзя убрать {-days} дн.: осталось {left} дн. Чтобы отключить клиента, нажми «⏸ Выключить»")
    return new


def set_expiry(cur: int, days: int, now: int) -> int:
    """Ровно столько-то дней: от сегодня либо с первого подключения, если его ещё не было."""
    if not 1 <= days <= MAX_DAYS:
        raise LimitError(f"Срок — от 1 до {MAX_DAYS} дней")
    return -days * DAY_MS if cur < 0 else now + days * DAY_MS
