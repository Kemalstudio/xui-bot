"""Какие устройства у клиента: модель, система, приложение, когда были на связи.

Сам VPN-протокол имя устройства не передаёт, Xray видит только IP. Но приложения
вроде Happ при обновлении подписки присылают модель, ОС и HWID, и панель 3x-ui их
хранит. Поэтому устройство видно, только если клиент подключён через подписку,
а «был на связи» — это время последнего обновления подписки, а не VPN-трафика.
"""
import html
import logging
import time
from pathlib import Path

from .xui import XUI, XUIError

log = logging.getLogger(__name__)

MAX_SHOWN = 10
MODELS_FILE = Path(__file__).resolve().parent.parent / "data" / "models.tsv"
_models: dict[str, str] | None = None


def nice_name(model: str) -> str | None:
    """SM-S921B -> Samsung Galaxy S24. Справочник скачивает install.sh; нет файла — None."""
    global _models
    if _models is None:
        _models = {}
        try:
            with open(MODELS_FILE, encoding="utf-8") as f:
                for line in f:
                    code, _, name = line.rstrip("\n").partition("\t")
                    if name:
                        _models.setdefault(code.upper(), name)
        except OSError:
            log.info("Справочника моделей нет (%s) — показываю коды", MODELS_FILE)
    return _models.get(model.strip().upper())


def title(d: dict, html_ok: bool = True) -> str:
    """«Samsung Galaxy S24 (SM-S921B)», а если модели нет в справочнике — просто код."""
    model = str(d.get("deviceModel") or "")
    name = nice_name(model) if model else None
    if not html_ok:
        return name or model or "устройство"
    if name:
        return f"<b>{html.escape(name)}</b> ({html.escape(model)})"
    return f"<b>{html.escape(model or 'неизвестная модель')}</b>"


def ago(ms: int | float | None) -> str:
    if not ms:
        return "—"
    s = max(0, time.time() - ms / 1000)
    if s < 120:
        return "только что"
    if s < 3600:
        return f"{int(s // 60)} мин назад"
    if s < 86400:
        return f"{int(s // 3600)} ч назад"
    return f"{int(s // 86400)} дн. назад"


def _icon(os_name: str) -> str:
    os_name = os_name.lower()
    if "android" in os_name or "ios" in os_name or "iphone" in os_name:
        return "📱"
    if "windows" in os_name or "mac" in os_name or "linux" in os_name:
        return "💻"
    return "📟"


def device_line(d: dict) -> str:
    os_name = str(d.get("deviceOs") or "")
    ua = str(d.get("userAgent") or "").split("/")
    app = " ".join(ua[:2]) if len(ua) >= 2 else ""
    system = " ".join(x for x in (os_name, str(d.get("osVersion") or "")) if x)
    details = " · ".join(html.escape(x) for x in (system, app) if x)
    return (f"{'🚫' if d.get('blocked') else _icon(os_name)} {title(d)}"
            + (f" · {details}" if details else "")
            + (f" · <code>{html.escape(str(d.get('fingerprint'))[:4])}</code>" if d.get("fingerprint") else "")
            + (" · <b>заблокирован</b>" if d.get("blocked") else "")
            + f"\n      был на связи {ago(d.get('lastSeen'))}, впервые {ago(d.get('firstSeen'))}")


def ip_line(x) -> str:
    if isinstance(x, dict):
        ip = x.get("ip") or x.get("IP") or "?"
        when = x.get("time") or ""
        return f"<code>{html.escape(str(ip))}</code>" + (f" ({html.escape(str(when))})" if when else "")
    return f"<code>{html.escape(str(x))}</code>"


async def hwids(xui: XUI, email: str) -> list[dict]:
    try:
        items = await xui.client_hwids(email)
    except XUIError as e:  # старая панель без HWID — просто не показываем
        log.warning("Не удалось получить устройства %s: %s", email, e)
        return []
    items = [d for d in items if isinstance(d, dict)] if isinstance(items, list) else []
    return sorted(items, key=lambda d: d.get("lastSeen") or 0, reverse=True)


async def find(xui: XUI, email: str, hwid_id: int) -> dict | None:
    return next((d for d in await hwids(xui, email) if d.get("id") == hwid_id), None)


def label(d: dict) -> str:
    fp = str(d.get("fingerprint") or "")
    return (title(d)
            + (f" (<code>{html.escape(fp[:4])}</code>)" if fp else ""))


async def ips(xui: XUI, email: str) -> list:
    try:
        items = await xui.client_ips(email)
    except XUIError as e:
        log.warning("Не удалось получить IP %s: %s", email, e)
        return []
    return items if isinstance(items, list) else []


async def block(xui: XUI, email: str, *, online: bool) -> str:
    """Текстовый блок про устройства клиента для Telegram."""
    devs, addr = await hwids(xui, email), await ips(xui, email)
    parts = []
    if online:
        parts.append("🟢 <b>Сейчас онлайн</b>"
                     + (": " + ", ".join(ip_line(x) for x in addr[:5]) if addr else ""))
    if devs:
        parts.append(f"Устройства ({len(devs)}):\n" + "\n".join(device_line(d) for d in devs[:MAX_SHOWN])
                     + (f"\n…и ещё {len(devs) - MAX_SHOWN}" if len(devs) > MAX_SHOWN else ""))
    else:
        parts.append("Устройства не видны: клиент не подключался через подписку Happ")
    return "\n".join(parts)


NOTE = ("ℹ️ Модель телефона присылает приложение (Happ) при обновлении подписки. "
        "Какое именно из устройств сейчас в VPN, сервер не видит: он знает только IP.")
