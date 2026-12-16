"""🚨 Тревоги: бот сам раз в 5 минут проверяет сервер и клиентов и пишет админам.

Что ловим:
  * ключ раздали — у клиента больше устройств (из подписки Happ), чем разрешено;
  * новое устройство у клиента;
  * много трафика за час (обычно торренты — из-за них жалобы хостеру);
  * похоже на блокировку IP — онлайн резко упал до нуля и держится, а Xray работает;
    по желанию проверяем доступность сервера из выбранной страны через check-host.net;
  * панель не отвечает, Xray остановлен, процессор / память / диск > 90%;
  * утренняя сводка.

Бот живёт на этом же сервере: если сервер выключится целиком, предупредить будет некому.
"""
import asyncio
import html
import json
import logging
import os
import time
from datetime import datetime, timedelta, timezone
from pathlib import Path

import httpx
from aiogram import Bot, F, Router
from aiogram.types import CallbackQuery
from aiogram.types import InlineKeyboardButton as B
from aiogram.types import InlineKeyboardMarkup

from . import devices
from . import keyboards as K
from .config import Config
from .handlers import clip, edit, fmt_bytes
from .limits import DAY_MS, GB
from .xui import XUI

log = logging.getLogger(__name__)
router = Router()

INTERVAL = 300                # проверка раз в 5 минут
ACTIVE_DAYS = 3               # устройство считается живым, если обновляло подписку за 3 дня
HIGH = 90                     # % процессора / памяти / диска
MUTE = 86400                  # «не напоминать 24 ч»
STATE_FILE = Path(os.getenv("STATE_DIRECTORY") or Path(__file__).resolve().parent.parent / "data") / "alerts.json"
CHECK_HOST = "https://check-host.net"

TOGGLES = [  # ключ, текст кнопки
    ("limit", "Ключ раздали (устройств больше лимита)"),
    ("newdev", "Новое устройство у клиента"),
    ("traffic", "Много трафика за час"),
    ("block", "Похоже на блокировку IP"),
    ("server", "Проблемы с сервером"),
    ("summary", "Утренняя сводка"),
]
CHOICES = {  # пороги и время: допустимые значения
    "traffic_gb": [10, 20, 50, 100],
    "block_min": [15, 30, 60],
    "summary_hour": [7, 8, 9, 10, 12],
    "tz": [3, 4, 5, 6],
}
DEFAULTS = {**{k: True for k, _ in TOGGLES},
            "traffic_gb": 20, "block_min": 15, "summary_hour": 9, "tz": 5, "country": ""}


class Monitor:
    def __init__(self, bot: Bot, xui: XUI, cfg: Config):
        self.bot, self.xui, self.cfg = bot, xui, cfg
        self.s = self._load()
        self.task: asyncio.Task | None = None

    # ---------- хранение ----------

    def _load(self) -> dict:
        try:
            s = json.loads(STATE_FILE.read_text(encoding="utf-8"))
        except (OSError, ValueError):
            s = {}
        s["conf"] = {**DEFAULTS, **s.get("conf", {})}
        for key in ("known", "mutes", "sent", "limcnt", "samples", "flags", "fails"):
            s.setdefault(key, {})
        return s

    def save(self) -> None:
        try:
            STATE_FILE.parent.mkdir(parents=True, exist_ok=True)
            tmp = STATE_FILE.with_suffix(".tmp")
            tmp.write_text(json.dumps(self.s, ensure_ascii=False), encoding="utf-8")
            tmp.replace(STATE_FILE)
        except OSError as e:
            log.warning("Не удалось сохранить %s: %s", STATE_FILE, e)

    @property
    def conf(self) -> dict:
        return self.s["conf"]

    def local_now(self) -> datetime:
        return datetime.now(timezone.utc) + timedelta(hours=self.conf["tz"])

    # ---------- отправка ----------

    async def notify(self, text: str, rows: list[list[B]] | None = None) -> None:
        markup = K.kb(*rows) if rows else None
        for admin in self.cfg.admin_ids:
            try:
                await self.bot.send_message(admin, clip(text), reply_markup=markup, disable_web_page_preview=True)
            except Exception as e:
                log.warning("Не удалось отправить тревогу %s: %s", admin, e)

    async def alert(self, key: str, text: str, rows: list[list[B]] | None = None,
                    cooldown: int = 3600, force: bool = False) -> None:
        """Тревога с ключом: не чаще раза в cooldown и молчит, если её заглушили кнопкой 🔕."""
        now = time.time()
        if self.s["mutes"].get(key, 0) > now:
            return
        if not force and now - self.s["sent"].get(key, 0) < cooldown:
            return
        self.s["sent"][key] = now
        await self.notify(text, (rows or []) + [[B(text="🔕 Не напоминать 24 ч", callback_data=f"mute:{key}")]])

    # ---------- цикл ----------

    def start(self) -> None:
        self.task = asyncio.create_task(self.run())

    async def run(self) -> None:
        await asyncio.sleep(30)  # даём панели и боту подняться
        while True:
            try:
                await self.tick()
            except asyncio.CancelledError:
                raise
            except Exception:
                log.exception("Проверка тревог упала")
            self.save()
            await asyncio.sleep(INTERVAL)

    async def tick(self) -> None:
        try:
            status = await self.xui.server_status()
        except Exception as e:
            await self.panel_down(str(e))
            return
        await self.recovered("panel", "✅ Панель снова отвечает")
        await self.check_server(status)
        clients = await self.xui.clients()
        onlines = set(await self.xui.onlines())
        await self.check_clients(clients)
        await self.check_block(len(onlines), status)
        await self.check_summary(clients, onlines, status)

    # ---------- сервер ----------

    def _twice(self, key: str, bad: bool) -> bool:
        """True, если проблема держится вторую проверку подряд — чтобы не пугать из-за секундного сбоя."""
        n = self.s["fails"].get(key, 0) + 1 if bad else 0
        self.s["fails"][key] = n
        return n >= 2

    async def recovered(self, key: str, text: str) -> None:
        self.s["fails"][key] = 0
        if self.s["flags"].pop(key, None) and self.conf["server"]:
            await self.notify(text)

    async def panel_down(self, err: str) -> None:
        if self._twice("panel", True) and self.conf["server"]:
            self.s["flags"]["panel"] = True
            await self.alert("srv:panel", "🆘 <b>Панель 3x-ui не отвечает</b> уже 5+ минут\n"
                                          f"<code>{html.escape(err[:300])}</code>", cooldown=1800)

    async def check_server(self, st: dict) -> None:
        xr = st.get("xray") or {}
        if self._twice("xray", xr.get("state") != "running"):
            self.s["flags"]["xray"] = True
            if self.conf["server"]:
                await self.alert("srv:xray", f"🆘 <b>Xray не работает</b> ({html.escape(str(xr.get('state')))})\n"
                                             "VPN у клиентов сейчас не работает."
                                             + (f"\n<code>{html.escape(xr['errorMsg'][:300])}</code>"
                                                if xr.get("errorMsg") else ""),
                                 [[B(text="🔁 Перезапустить Xray", callback_data="restart?")]], cooldown=1800)
        elif xr.get("state") == "running" and self.s["fails"].get("xray") == 0:
            await self.recovered("xray", "✅ Xray снова работает")

        loads = {"Процессор": st.get("cpu", 0) or 0,
                 "Память": _pct(st.get("mem")),
                 "Диск": _pct(st.get("disk"))}
        for name, value in loads.items():
            if self._twice(f"load:{name}", value >= HIGH) and self.conf["server"]:
                await self.alert(f"srv:{name}", f"⚠️ <b>{name} загружен на {value:.0f}%</b>\n"
                                                "Клиентам может быть медленно.",
                                 [[B(text="🖥 Статус сервера", callback_data="status")]], cooldown=3 * 3600)

    # ---------- клиенты: устройства и трафик ----------

    async def check_clients(self, clients: list[dict]) -> None:
        now_ms = time.time() * 1000
        alive = set()
        for c in clients:
            rid, email = c.get("id"), c.get("email", "")
            key = str(rid)
            alive.add(key)
            devs = await devices.hwids(self.xui, email)
            ids = [d.get("id") for d in devs]

            # новое устройство (первый раз клиента только запоминаем, без тревоги)
            known = self.s["known"].get(key)
            if known is not None and self.conf["newdev"]:
                for d in devs:
                    if d.get("id") not in known:
                        await self.alert(f"new:{rid}", f"📱 У <b>{html.escape(email)}</b> новое устройство:\n"
                                                       f"{devices.device_line(d)}",
                                         [_client_row(rid)], cooldown=0)
            self.s["known"][key] = ids

            # ключ раздали: живых устройств больше лимита
            limit = c.get("limitHwid") or c.get("limitIp") or 0
            active = [d for d in devs if not d.get("blocked")
                      and now_ms - (d.get("lastSeen") or 0) < ACTIVE_DAYS * DAY_MS]
            if limit and len(active) > limit:
                grew = len(active) > self.s["limcnt"].get(key, 0)
                self.s["limcnt"][key] = len(active)
                if self.conf["limit"]:
                    names = "\n".join(f"• {devices.label(d)} — {devices.ago(d.get('lastSeen'))}" for d in active[:8])
                    await self.alert(
                        f"lim:{rid}",
                        f"🚨 <b>{html.escape(email)}</b>: {len(active)} устройств при лимите {limit}\n"
                        f"Похоже, ключ раздали. Чем больше людей знают ключ, тем выше риск блокировки.\n\n"
                        f"{names}\n\nЛишний телефон: 📱 Устройства → нажать на него → 🗑 Убрать из подписки или 🚫 Отключить.",
                        [_client_row(rid), [B(text="⏸ Выключить клиента", callback_data=f"tog?:{rid}")]],
                        cooldown=6 * 3600, force=grew)
            else:
                self.s["limcnt"].pop(key, None)

            # трафик за последний час
            t = c.get("traffic") or {}
            used = t.get("up", 0) + t.get("down", 0)
            now = time.time()
            samples = [s for s in self.s["samples"].get(key, []) if now - s[0] <= 3600 + 60 and s[1] <= used]
            samples.append([now, used])
            self.s["samples"][key] = samples
            hour = used - samples[0][1]
            if self.conf["traffic"] and hour >= self.conf["traffic_gb"] * GB:
                await self.alert(f"trf:{rid}", f"📦 <b>{html.escape(email)}</b> скачал {fmt_bytes(hour)} за последний час\n"
                                               "Так бывает при торрентах: из-за них хостер присылает жалобы, "
                                               "а сервер становится заметнее.",
                                 [_client_row(rid), [B(text="⏸ Выключить клиента", callback_data=f"tog?:{rid}")]],
                                 cooldown=3 * 3600)

        for part in ("known", "limcnt", "samples"):  # удалённые клиенты
            for key in set(self.s[part]) - alive:
                del self.s[part][key]

    # ---------- похоже на блокировку ----------

    async def check_block(self, online: int, st: dict) -> None:
        b = self.s["flags"].setdefault("block", {"last": 0, "zero_since": 0, "drop_from": 0, "alerted": False})
        now = time.time()
        running = (st.get("xray") or {}).get("state") == "running"
        if online > 0:
            if b["alerted"] and self.conf["block"]:
                await self.notify(f"✅ Клиенты снова подключаются: онлайн {online}")
            b.update(last=online, zero_since=0, drop_from=0, alerted=False)
            return
        if b["last"] > 0:  # только что упало до нуля
            b.update(zero_since=now, drop_from=b["last"], last=0)
        # Резкое падение с 2+ до 0 и тишина block_min минут. Если клиенты уходили по одному — это не блокировка.
        if (running and not b["alerted"] and b["drop_from"] >= 2 and b["zero_since"]
                and now - b["zero_since"] >= self.conf["block_min"] * 60 and self.conf["block"]):
            b["alerted"] = True
            text = (f"⚠️ <b>Возможно, IP сервера заблокирован</b>\n"
                    f"Было онлайн {b['drop_from']}, а уже {int((now - b['zero_since']) // 60)} мин — никого. "
                    "Xray при этом работает.\n"
                    "Это может быть и случайность (все разом отключились), проверь со своего телефона.")
            if self.conf["country"]:
                text += "\n\n" + await self.reachability()
            await self.alert("blk", text, [[B(text="🌍 Проверить доступность", callback_data="al:reach")]],
                             cooldown=0)

    async def reachability(self) -> str:
        country = self.conf["country"]
        if not country:
            return "🌍 Страна для проверки не выбрана: 🚨 Тревоги → 🌍 Страна"
        port = next((ib.get("port") for ib in await self.xui.inbounds() if ib.get("enable", True)), 443)
        try:
            return await check_host(country, self.cfg.server_host, port)
        except Exception as e:
            log.warning("check-host: %s", e)
            return f"🌍 Не удалось проверить через check-host.net: {html.escape(str(e)[:200])}"

    # ---------- сводка ----------

    async def check_summary(self, clients: list[dict], onlines: set, st: dict) -> None:
        now = self.local_now()
        day = now.strftime("%Y-%m-%d")
        if (not self.conf["summary"] or now.hour != self.conf["summary_hour"]
                or self.s["flags"].get("summary_day") == day):
            return
        self.s["flags"]["summary_day"] = day
        await self.notify(await self.summary(clients, onlines, st), [K.back("clients", "📋 Клиенты")])

    async def summary(self, clients: list[dict] | None = None, onlines: set | None = None,
                      st: dict | None = None) -> str:
        clients = clients if clients is not None else await self.xui.clients()
        onlines = onlines if onlines is not None else set(await self.xui.onlines())
        st = st if st is not None else await self.xui.server_status()
        now_ms = time.time() * 1000
        off = [c for c in clients if not c.get("enable", True)]
        expiring, low, over = [], [], []
        for c in clients:
            name = html.escape(c.get("email", ""))
            exp = c.get("expiryTime", 0) or 0
            if 0 < exp - now_ms <= 3 * DAY_MS:
                expiring.append(f"{name} — {max(1, int((exp - now_ms) // DAY_MS) + 1)} дн.")
            total = c.get("totalGB", 0) or 0
            t = c.get("traffic") or {}
            used = t.get("up", 0) + t.get("down", 0)
            if total and used >= total * 0.9:
                low.append(f"{name} — осталось {fmt_bytes(max(0, total - used))}")
            if str(c.get("id")) in self.s["limcnt"]:
                over.append(f"{name} — {self.s['limcnt'][str(c.get('id'))]} устр. при лимите "
                            f"{c.get('limitHwid') or c.get('limitIp')}")
        xr = (st.get("xray") or {}).get("state")
        lines = [
            f"☀️ <b>Сводка на {self.local_now().strftime('%d.%m %H:%M')}</b>",
            f"Клиентов: {len(clients)} · онлайн: {len(onlines)} · выключено: {len(off)}",
            f"Xray: {'🟢 работает' if xr == 'running' else '🔴 ' + html.escape(str(xr))} · "
            f"CPU {st.get('cpu', 0):.0f}% · RAM {_pct(st.get('mem')):.0f}% · диск {_pct(st.get('disk')):.0f}%",
        ]
        for title, items in (("⏳ Скоро кончится срок", expiring), ("📦 Кончается трафик", low),
                             ("🚨 Больше устройств, чем разрешено", over)):
            if items:
                lines.append(f"\n{title}:\n" + "\n".join(f"• {x}" for x in items))
        if not (expiring or low or over):
            lines.append("\n✅ Всё спокойно")
        return "\n".join(lines)


# ---------- хелперы ----------

def _pct(x) -> float:
    x = x or {}
    return 100 * x.get("current", 0) / x["total"] if x.get("total") else 0


def _client_row(rid) -> list[B]:
    return [B(text="📱 Устройства", callback_data=f"dev:{rid}"), B(text="👤 Клиент", callback_data=f"c:{rid}")]


async def check_host(country: str, host: str, port: int) -> str:
    """Открывается ли порт сервера из выбранной страны (узлы check-host.net)."""
    async with httpx.AsyncClient(timeout=20, headers={"Accept": "application/json"}) as h:
        nodes = (await h.get(f"{CHECK_HOST}/nodes/hosts")).json().get("nodes", {})
        sel = [n for n, v in nodes.items() if (v.get("location") or [""])[0] == country][:4]
        if not sel:
            return "🌍 В этой стране у check-host.net нет узлов"
        req = (await h.get(f"{CHECK_HOST}/check-tcp",
                           params=[("host", f"{host}:{port}")] + [("node", n) for n in sel])).json()
        res: dict = {}
        for _ in range(10):
            await asyncio.sleep(2)
            res = (await h.get(f"{CHECK_HOST}/check-result/{req['request_id']}")).json()
            if all(res.get(n) is not None for n in sel):
                break
    ok, lines = 0, []
    for n in sel:
        loc = nodes[n].get("location") or ["", "", ""]
        city = html.escape(loc[2] if len(loc) > 2 else n)
        r = res.get(n)
        if r and isinstance(r[0], dict) and "time" in r[0]:
            ok += 1
            lines.append(f"✅ {city}: доступен ({r[0]['time'] * 1000:.0f} мс)")
        elif r and isinstance(r[0], dict):
            lines.append(f"❌ {city}: {html.escape(str(r[0].get('error', 'недоступен')))}")
        else:
            lines.append(f"⏳ {city}: не ответил")
    verdict = ("🟢 Из страны сервер доступен" if ok == len(sel)
               else "🔴 Из страны сервер НЕ доступен — похоже на блокировку IP" if ok == 0
               else "🟡 Доступен не отовсюду")
    return (f"🌍 <b>Проверка из {html.escape(nodes[sel[0]]['location'][1])}</b> (порт {port})\n"
            + "\n".join(lines) + f"\n{verdict}\n"
            "ℹ️ Проверяется только, открывается ли порт. Блокировку самого VPN-протокола так не увидеть.")


# ---------- меню «🚨 Тревоги» ----------

def alerts_menu(m: Monitor) -> tuple[str, InlineKeyboardMarkup]:
    c = m.conf
    rows = [[B(text=f"{'✅' if c[k] else '▫️'} {t}", callback_data=f"al:t:{k}")] for k, t in TOGGLES]
    rows += [[B(text=f"🌍 Страна для проверки: {c['country'].upper() or 'не выбрана'}", callback_data="al:cc")],
             [B(text="⚙️ Пороги и время", callback_data="al:set")],
             [B(text="📊 Сводка сейчас", callback_data="al:sum"),
              B(text="🌍 Доступность", callback_data="al:reach")],
             K.back()]
    text = ("🚨 <b>Тревоги</b>\nБот проверяет сервер и клиентов каждые 5 минут и сразу пишет сюда.\n\n"
            f"• Много трафика: больше {c['traffic_gb']} ГБ за час\n"
            f"• Блокировка: онлайн упал до нуля и {c['block_min']} мин никого\n"
            f"• Сводка: каждый день в {c['summary_hour']:02d}:00 (UTC+{c['tz']}, сейчас "
            f"{m.local_now().strftime('%H:%M')})\n"
            "• Устройства считаются по подписке Happ: у кого ключ вставлен ссылкой vless://, тех не видно")
    return text, K.kb(*rows)


def settings_menu(m: Monitor) -> tuple[str, InlineKeyboardMarkup]:
    c = m.conf

    def row(key: str, fmt) -> list[B]:
        return [B(text=("✅" if c[key] == v else "") + fmt(v), callback_data=f"al:v:{key}:{v}") for v in CHOICES[key]]
    return ("⚙️ <b>Пороги и время</b>\nНажми нужное значение, текущее отмечено ✅.\n\n"
            "📦 — тревога, если клиент скачал за час больше стольких ГБ\n"
            "⚠️ — «похоже на блокировку», если никого онлайн дольше стольких минут\n"
            "☀️ — во сколько присылать утреннюю сводку\n"
            "🕐 — твой часовой пояс (UTC+…)",
            K.kb([B(text="📦 ГБ за час:", callback_data="al:noop")], row("traffic_gb", lambda v: f"{v}"),
                 [B(text="⚠️ Минут без клиентов:", callback_data="al:noop")], row("block_min", lambda v: f"{v}"),
                 [B(text="☀️ Сводка в:", callback_data="al:noop")], row("summary_hour", lambda v: f"{v}:00"),
                 [B(text="🕐 Часовой пояс:", callback_data="al:noop")], row("tz", lambda v: f"+{v}"),
                 K.back("al")))


@router.callback_query(F.data == "al")
async def alerts(cb: CallbackQuery, monitor: Monitor) -> None:
    await edit(cb, *alerts_menu(monitor))


@router.callback_query(F.data.startswith("al:t:"))
async def alerts_toggle(cb: CallbackQuery, monitor: Monitor) -> None:
    key = cb.data.split(":")[2]
    if key in dict(TOGGLES):
        monitor.conf[key] = not monitor.conf[key]
        monitor.save()
    await edit(cb, *alerts_menu(monitor))


@router.callback_query(F.data == "al:set")
async def alerts_settings(cb: CallbackQuery, monitor: Monitor) -> None:
    await edit(cb, *settings_menu(monitor))


@router.callback_query(F.data.startswith("al:v:"))
async def alerts_value(cb: CallbackQuery, monitor: Monitor) -> None:
    _, _, key, value = cb.data.split(":")
    if key in CHOICES and int(value) in CHOICES[key]:
        monitor.conf[key] = int(value)
        monitor.save()
    await edit(cb, *settings_menu(monitor))


@router.callback_query(F.data == "al:noop")
async def alerts_noop(cb: CallbackQuery) -> None:
    await cb.answer()


@router.callback_query(F.data == "al:cc")
async def alerts_country(cb: CallbackQuery, monitor: Monitor) -> None:
    async with httpx.AsyncClient(timeout=20, headers={"Accept": "application/json"}) as h:
        nodes = (await h.get(f"{CHECK_HOST}/nodes/hosts")).json().get("nodes", {})
    countries = sorted({(v["location"][0], v["location"][1]) for v in nodes.values() if v.get("location")},
                       key=lambda x: x[1])
    btns = [B(text=("✅ " if cc == monitor.conf["country"] else "") + name, callback_data=f"al:c:{cc}")
            for cc, name in countries]
    await edit(cb, "🌍 <b>Откуда проверять доступность сервера</b>\n"
                   "Выбери страну клиентов или ближайшую к ней. Узлы check-host.net пробуют открыть порт VPN.\n"
                   "Для проверки на check-host.net отправляется IP сервера.",
               K.kb(*K.grid(btns, 3), [B(text="▫️ Не проверять", callback_data="al:c:-")], K.back("al")))


@router.callback_query(F.data.startswith("al:c:"))
async def alerts_country_set(cb: CallbackQuery, monitor: Monitor) -> None:
    cc = cb.data.split(":")[2]
    monitor.conf["country"] = "" if cc == "-" else cc[:2].lower()
    monitor.save()
    await edit(cb, *alerts_menu(monitor))


@router.callback_query(F.data == "al:sum")
async def alerts_summary(cb: CallbackQuery, monitor: Monitor) -> None:
    await edit(cb, await monitor.summary(), K.kb([B(text="🔄 Обновить", callback_data="al:sum")], K.back("al")))


@router.callback_query(F.data == "al:reach")
async def alerts_reach(cb: CallbackQuery, monitor: Monitor) -> None:
    if not monitor.conf["country"]:
        await cb.answer("Сначала выбери страну: 🚨 Тревоги → 🌍 Страна", show_alert=True)
        return
    await cb.answer("Проверяю, это ~20 секунд…")
    text = await monitor.reachability()
    await cb.message.answer(text, reply_markup=K.kb([B(text="🔄 Ещё раз", callback_data="al:reach")], K.back("al")))


@router.callback_query(F.data.startswith("mute:"))
async def mute(cb: CallbackQuery, monitor: Monitor) -> None:
    key = cb.data[len("mute:"):]
    monitor.s["mutes"][key] = time.time() + MUTE
    monitor.save()
    await cb.answer("🔕 Эта тревога молчит 24 часа")
    try:
        await cb.message.edit_reply_markup(
            reply_markup=K.kb(*[r for r in cb.message.reply_markup.inline_keyboard
                                if not any((b.callback_data or "").startswith("mute:") for b in r)]))
    except Exception:
        pass
