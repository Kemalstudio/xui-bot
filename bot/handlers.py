"""Меню, карточка клиента и действия с ним."""
import html
import logging
import math
import re
import time
import uuid
from datetime import datetime

from aiogram import F, Router
from aiogram.exceptions import TelegramBadRequest
from aiogram.filters import CommandStart, StateFilter
from aiogram.fsm.context import FSMContext
from aiogram.fsm.state import State, StatesGroup
from aiogram.types import BufferedInputFile, CallbackQuery, InlineKeyboardMarkup, Message
from aiogram.types import InlineKeyboardButton as B

from . import devices
from . import keyboards as K
from .limits import DAY_MS, LimitError, parse_change, set_expiry, set_traffic, shift_expiry, shift_traffic
from .links import qr_png
from .xui import XUI, XUIError

log = logging.getLogger(__name__)
router = Router()

MENU_TEXT = "🛡 <b>Панель 3x-ui</b>\nВыбери действие:"
NAME_RE = re.compile(r"^[A-Za-z0-9_.-]{2,32}$")  # имя клиента (в панели это email)
NAME_RULES = "латиница, цифры, <code>- _ .</code>, 2–32 символа"


class Change(StatesGroup):
    """Ждём от админа своё число для клиента rid."""
    days = State()
    gb = State()
    name = State()
    note = State()


class Ann(StatesGroup):
    """Ждём текст объявления для Happ."""
    text = State()


LIMIT_HELP = ("ℹ️ Лимит телефонов проверяет панель при загрузке подписки: телефон сверх лимита "
              "или без ID получит отказ, даже если ему переслали Happ-ссылку.")
NOTE_MAX = 200
ANN_MAX = 200


# ---------- утилиты ----------

def fmt_bytes(n: int | float) -> str:
    for unit in ("B", "KB", "MB", "GB", "TB"):
        if n < 1024:
            return f"{n:.1f} {unit}"
        n /= 1024
    return f"{n:.1f} PB"


def fmt_expiry(ms: int) -> str:
    if not ms:
        return "♾ бессрочно"
    if ms < 0:
        return f"{abs(ms) // DAY_MS} дн. с первого подключения"
    left = (ms - time.time() * 1000) / DAY_MS
    date = datetime.fromtimestamp(ms / 1000).strftime("%d.%m.%Y")
    return f"{date} (истёк)" if left < 0 else f"{date} (осталось {math.ceil(left)} дн.)"


async def edit(cb: CallbackQuery, text: str, markup=None) -> None:
    try:
        await cb.message.edit_text(text, reply_markup=markup, disable_web_page_preview=True)
    except TelegramBadRequest as e:
        if "not modified" not in str(e):
            # сообщение могло быть фото (QR) — тогда шлём новое
            await cb.message.answer(text, reply_markup=markup, disable_web_page_preview=True)
    await cb.answer()


def clip(text: str, limit: int = 4000) -> str:
    """Telegram не примет сообщение длиннее 4096 символов. Режем по строке, чтобы не порвать HTML."""
    if len(text) <= limit:
        return text
    cut = text.rfind("\n", 0, limit - 20)
    return text[:cut if cut > 0 else limit - 20] + "\n…"


def rid_of(data: str) -> int:
    return int(data.split(":")[1])


HAPP_HINT = ("📲 Как добавить: скопируй ссылку → Happ → ➕ → «Вставить из буфера», "
             "или отсканируй QR в Happ. Ключ внутри зашифрован и открывается только в Happ.")


async def send_link(target: Message, xui: XUI, c: dict, title: str, with_qr: bool) -> None:
    """Выдаём только зашифрованную Happ-ссылку на подписку: голую vless:// бот больше не показывает."""
    link = await xui.happ_link(c["id"])
    text = f"{title}\n\n<code>{html.escape(link)}</code>\n\n{HAPP_HINT}"
    if not with_qr:
        await target.answer(text, disable_web_page_preview=True)
    elif len(text) <= 1024:
        await target.answer_photo(BufferedInputFile(qr_png(link), "qr.png"), caption=text)
    else:  # подпись к фото не длиннее 1024 символов
        await target.answer_photo(BufferedInputFile(qr_png(link), "qr.png"), caption=title)
        await target.answer(text, disable_web_page_preview=True)


# ---------- главное меню ----------

@router.message(CommandStart())
async def start(msg: Message, state: FSMContext) -> None:
    await state.clear()
    await msg.answer(MENU_TEXT, reply_markup=K.main_menu())


@router.callback_query(F.data == "menu")
async def menu(cb: CallbackQuery, state: FSMContext) -> None:
    await state.clear()
    await edit(cb, MENU_TEXT, K.main_menu())


# ---------- кто онлайн ----------

@router.callback_query(F.data == "online")
async def online(cb: CallbackQuery, xui: XUI) -> None:
    emails = await xui.onlines()
    if emails:
        blocks = [f"👤 <b>{html.escape(e)}</b>\n{await devices.block(xui, e, online=True)}" for e in emails]
        text = f"👥 <b>Сейчас онлайн: {len(emails)}</b>\n\n" + "\n\n".join(blocks) + f"\n\n{devices.NOTE}"
    else:
        text = "👥 Сейчас никто не подключён"
    await edit(cb, clip(text), K.kb([B(text="🔄 Обновить", callback_data="online")], K.back()))


# ---------- список и карточка ----------

@router.callback_query(F.data == "clients")
async def clients(cb: CallbackQuery, xui: XUI) -> None:
    online_set = set(await xui.onlines())
    rows = []
    for c in await xui.clients():
        dot = "🟢" if c.get("email") in online_set else ("⚪️" if c.get("enable", True) else "🔴")
        rows.append([B(text=f"{dot} {c.get('email')}"[:60], callback_data=f"c:{c['id']}")])
    rows.append([B(text="➕ Создать клиента", callback_data="nc:start")])
    rows.append(K.back())
    text = ("📋 <b>Клиенты</b>\n🟢 онлайн · ⚪️ офлайн · 🔴 выключен"
            if len(rows) > 2 else "Клиентов пока нет")
    await edit(cb, text, K.kb(*rows))


@router.callback_query(F.data.startswith("c:"))
async def client_card(cb: CallbackQuery, xui: XUI, state: FSMContext) -> None:
    await state.clear()
    await render_card(cb, xui, rid_of(cb.data))


async def card(xui: XUI, rid: int, note: str = "") -> tuple[str, InlineKeyboardMarkup]:
    c = await xui.client(rid)
    t = c.get("traffic") or {}
    used = t.get("up", 0) + t.get("down", 0)
    total = c.get("totalGB", 0)
    is_online = c["email"] in set(await xui.onlines())
    text = (
        (f"{note}\n\n" if note else "")
        + f"👤 <b>{html.escape(c['email'])}</b>\n"
        + (f"📝 <i>{html.escape(c['comment'])}</i>\n" if c.get("comment") else "")
        + f"Статус: {'🟢 онлайн' if is_online else '⚪️ офлайн'} · "
        f"{'включён' if c.get('enable', True) else '🔴 выключен'}\n"
        f"UUID: <code>{c.get('uuid', '—')}</code>\n"
        f"Трафик: {fmt_bytes(used)} / {fmt_bytes(total) if total else '♾'}"
        f"  (⬆️ {fmt_bytes(t.get('up', 0))} ⬇️ {fmt_bytes(t.get('down', 0))})\n"
        f"Срок: {fmt_expiry(c.get('expiryTime', 0))}\n"
        f"Телефонов: {c.get('limitHwid') or '♾'}"
    )
    return text, K.client_menu(rid, c.get("enable", True))


async def render_card(cb: CallbackQuery, xui: XUI, rid: int, note: str = "") -> None:
    text, markup = await card(xui, rid, note)
    await edit(cb, text, markup)


# ---------- ссылка / QR / Happ ----------

@router.callback_query(F.data.startswith(("link:", "happ:")))  # happ: — кнопки из старых сообщений
async def link(cb: CallbackQuery, xui: XUI) -> None:
    c = await xui.client(rid_of(cb.data))
    await send_link(cb.message, xui, c, f"🔐 <b>Happ-ссылка для {html.escape(c['email'])}</b> (нажми, чтобы скопировать)",
                    False)
    await cb.answer()


@router.callback_query(F.data.startswith("qr:"))
async def qr(cb: CallbackQuery, xui: XUI) -> None:
    c = await xui.client(rid_of(cb.data))
    await send_link(cb.message, xui, c, f"📷 <b>{html.escape(c['email'])}</b> — QR для Happ", True)
    await cb.answer()


# ---------- срок ----------

async def apply_term(xui: XUI, rid: int, sign: str, n: int) -> str:
    """sign «+»/«-» — сдвинуть срок на n дней, «» — поставить ровно n дней. Возвращает итог."""
    c = await xui.client(rid)
    cur, now = c.get("expiryTime", 0), int(time.time() * 1000)
    try:
        if sign:
            new = shift_expiry(cur, n if sign == "+" else -n, now)
        else:
            new = set_expiry(cur, n, now)
    except LimitError as e:
        return f"⚠️ {e}"
    fields = {"expiryTime": new}
    if sign == "+" or (cur > 0 and new > cur):
        fields["enable"] = True  # продлили истёкшего — включаем обратно
    await xui.update_client(c["email"], fields)
    log.info("Срок %s: %s → %s", c["email"], cur, new)
    if not sign:
        return f"✅ Установлен срок {n} дн."
    return f"✅ Продлено на {n} дн." if sign == "+" else f"✅ Сокращено на {n} дн."


@router.callback_query(F.data.startswith("ext:"))
async def extend_ask(cb: CallbackQuery, xui: XUI, state: FSMContext) -> None:
    await state.clear()
    rid = rid_of(cb.data)
    c = await xui.client(rid)
    await edit(cb, f"⏳ Срок <b>{html.escape(c['email'])}</b>\n"
                   f"Сейчас: {fmt_expiry(c.get('expiryTime', 0))}\n\nПродлить или сократить:", K.term_menu(rid))


@router.callback_query(F.data.startswith("ext!:"))
async def extend_do(cb: CallbackQuery, xui: XUI) -> None:
    _, rid, days = cb.data.split(":")
    rid, days = int(rid), int(days)
    note = await apply_term(xui, rid, "+" if days > 0 else "-", abs(days))
    await render_card(cb, xui, rid, note)


@router.callback_query(F.data.startswith("extc:"))
async def extend_custom(cb: CallbackQuery, state: FSMContext) -> None:
    rid = rid_of(cb.data)
    await state.set_state(Change.days)
    await state.update_data(rid=rid)
    await edit(cb, "✏️ Напиши число дней:\n<code>-7</code> — сократить на 7\n<code>+10</code> — продлить на 10\n"
                   "<code>30</code> — поставить ровно 30 дней от сегодня", K.kb(K.back(f"c:{rid}", "❌ Отмена")))


# ---------- трафик ----------

async def apply_traffic(xui: XUI, rid: int, sign: str, n: int) -> str:
    """sign «+»/«-» — изменить лимит на n ГБ, «» — поставить ровно n ГБ. Возвращает итог."""
    c = await xui.client(rid)
    total = c.get("totalGB", 0)
    try:
        if sign:
            new = shift_traffic(total, n if sign == "+" else -n)
        else:
            new = set_traffic(n)
    except LimitError as e:
        return f"⚠️ {e}"
    fields = {"totalGB": new}
    if total and new > total:
        fields["enable"] = True  # добавили тому, у кого трафик кончился, — включаем обратно
    await xui.update_client(c["email"], fields)
    log.info("Трафик %s: %s → %s", c["email"], total, new)
    note = f"✅ Лимит: {fmt_bytes(total) if total else '♾'} → {fmt_bytes(new)}"
    t = c.get("traffic") or {}
    used = t.get("up", 0) + t.get("down", 0)
    if used >= new:
        note += f"\n⚠️ Уже израсходовано {fmt_bytes(used)}, это не меньше лимита: панель отключит клиента"
    return note


@router.callback_query(F.data.startswith("add:"))
async def traffic_ask(cb: CallbackQuery, xui: XUI, state: FSMContext) -> None:
    await state.clear()
    rid = rid_of(cb.data)
    c = await xui.client(rid)
    total = c.get("totalGB", 0)
    t = c.get("traffic") or {}
    await edit(cb, f"📦 Трафик <b>{html.escape(c['email'])}</b>\n"
                   f"Лимит сейчас: {fmt_bytes(total) if total else '♾'}\n"
                   f"Израсходовано: {fmt_bytes(t.get('up', 0) + t.get('down', 0))}\n\n"
                   "Добавить или убрать:", K.traffic_menu(rid))


@router.callback_query(F.data.startswith("add!:"))
async def traffic_do(cb: CallbackQuery, xui: XUI) -> None:
    _, rid, gb = cb.data.split(":")
    rid, gb = int(rid), int(gb)
    note = await apply_traffic(xui, rid, "+" if gb > 0 else "-", abs(gb))
    await render_card(cb, xui, rid, note)


@router.callback_query(F.data.startswith("addc:"))
async def traffic_custom(cb: CallbackQuery, state: FSMContext) -> None:
    rid = rid_of(cb.data)
    await state.set_state(Change.gb)
    await state.update_data(rid=rid)
    await edit(cb, "✏️ Напиши число ГБ:\n<code>80</code> — поставить лимит ровно 80\n"
                   "<code>-20</code> — убрать 20\n<code>+15</code> — добавить 15",
               K.kb(K.back(f"c:{rid}", "❌ Отмена")))


# ---------- своё число (срок и трафик) ----------

@router.message(StateFilter(Change.days, Change.gb), F.text)
async def change_typed(msg: Message, state: FSMContext, xui: XUI) -> None:
    rid = (await state.get_data())["rid"]
    parsed = parse_change(msg.text)
    if parsed is None:
        await msg.answer("⚠️ Нужно целое число, например <code>80</code>, <code>-20</code> или <code>+15</code>:",
                         reply_markup=K.kb(K.back(f"c:{rid}", "❌ Отмена")))
        return
    apply = apply_term if await state.get_state() == Change.days.state else apply_traffic
    await state.clear()
    note = await apply(xui, rid, *parsed)
    text, markup = await card(xui, rid, note)
    await msg.answer(text, reply_markup=markup)


# ---------- переименование ----------

@router.callback_query(F.data.startswith("ren:"))
async def rename_ask(cb: CallbackQuery, xui: XUI, state: FSMContext) -> None:
    rid = rid_of(cb.data)
    c = await xui.client(rid)
    await state.set_state(Change.name)
    await state.update_data(rid=rid)
    await edit(cb, f"✏️ Новое имя для <b>{html.escape(c['email'])}</b>\n"
                   f"Напиши сообщением ({NAME_RULES}).\n\n"
                   "Ключ и подписка не меняются, VPN у клиента не отключится. "
                   "Новое имя появится в Happ после обновления подписки.",
               K.kb(K.back(f"c:{rid}", "❌ Отмена")))


@router.message(StateFilter(Change.name), F.text)
async def rename_typed(msg: Message, state: FSMContext, xui: XUI) -> None:
    rid = (await state.get_data())["rid"]
    cancel = K.kb(K.back(f"c:{rid}", "❌ Отмена"))
    new = msg.text.strip()
    if not NAME_RE.match(new):
        await msg.answer(f"⚠️ Только {NAME_RULES}. Попробуй ещё:", reply_markup=cancel)
        return
    clients_ = await xui.clients()
    c = next((x for x in clients_ if x.get("id") == rid), None)
    if c is None:
        await state.clear()
        await msg.answer("⚠️ Клиент не найден — обнови список", reply_markup=K.kb(K.back("clients")))
        return
    old = c["email"]
    if new == old:
        await msg.answer("Имя то же самое. Напиши другое:", reply_markup=cancel)
        return
    if any(x.get("email", "").lower() == new.lower() and x.get("id") != rid for x in clients_):
        await msg.answer(f"⚠️ Имя <b>{html.escape(new)}</b> уже занято. Напиши другое:", reply_markup=cancel)
        return
    await state.clear()
    await xui.update_client(old, {"email": new})
    log.info("Переименован клиент %s → %s", old, new)
    text, markup = await card(xui, rid, f"✅ Переименован: {html.escape(old)} → <b>{html.escape(new)}</b>")
    await msg.answer(text, reply_markup=markup)


# ---------- заметка (видна только админу) ----------

@router.callback_query(F.data.startswith("note:"))
async def note_ask(cb: CallbackQuery, xui: XUI, state: FSMContext) -> None:
    rid = rid_of(cb.data)
    c = await xui.client(rid)
    await state.set_state(Change.note)
    await state.update_data(rid=rid)
    cur = c.get("comment") or ""
    rows = [[B(text="🗑 Стереть заметку", callback_data=f"note-:{rid}")]] if cur else []
    await edit(cb, f"📝 Заметка для <b>{html.escape(c['email'])}</b>\n"
                   f"Сейчас: {html.escape(cur) if cur else '—'}\n\n"
                   f"Напиши новую заметку сообщением (до {NOTE_MAX} символов).\n"
                   "Её видишь только ты — в боте и в панели. Клиент в Happ её не видит.",
               K.kb(*rows, K.back(f"c:{rid}", "❌ Отмена")))


@router.message(StateFilter(Change.note), F.text)
async def note_typed(msg: Message, state: FSMContext, xui: XUI) -> None:
    rid = (await state.get_data())["rid"]
    text = msg.text.strip()
    if len(text) > NOTE_MAX:
        await msg.answer(f"⚠️ Слишком длинно: {len(text)} символов, можно до {NOTE_MAX}. Напиши короче:",
                         reply_markup=K.kb(K.back(f"c:{rid}", "❌ Отмена")))
        return
    await state.clear()
    c = await xui.client(rid)
    await xui.update_client(c["email"], {"comment": text})
    log.info("Заметка %s изменена", c["email"])
    text_, markup = await card(xui, rid, "✅ Заметка сохранена")
    await msg.answer(text_, reply_markup=markup)


@router.callback_query(F.data.startswith("note-:"))
async def note_clear(cb: CallbackQuery, xui: XUI, state: FSMContext) -> None:
    await state.clear()
    rid = rid_of(cb.data)
    c = await xui.client(rid)
    await xui.update_client(c["email"], {"comment": ""})
    await render_card(cb, xui, rid, "🗑 Заметка стёрта")


# ---------- объявление в Happ (одно для всех клиентов) ----------

def ann_preview(text: str, name: str) -> str:
    return html.escape(text.replace("{{EMAIL}}", name))


async def publish_announce(xui: XUI, text: str) -> None:
    await xui.set_setting("subAnnounce", text)
    # сервер подписок читает настройки при запуске — без перезапуска панели Happ увидит старый текст
    await xui.restart_panel()
    log.info("Объявление в Happ: %r", text)


@router.callback_query(F.data == "ann")
async def announce_ask(cb: CallbackQuery, xui: XUI, state: FSMContext) -> None:
    await state.clear()
    await state.set_state(Ann.text)
    cur = (await xui.settings()).get("subAnnounce") or ""
    rows = [[B(text="🗑 Убрать объявление", callback_data="ann-?")]] if cur else []
    await edit(cb, "📢 <b>Объявление в Happ</b>\n"
                   "Его видят <b>все</b> клиенты вверху подписки, после её обновления.\n\n"
                   f"Сейчас: {html.escape(cur) if cur else '— нет'}\n\n"
                   f"Напиши новый текст сообщением (до {ANN_MAX} символов).\n"
                   "<code>{{EMAIL}}</code> заменится на имя клиента, например:\n"
                   "<code>Привет, {{EMAIL}}! Оплата до 5 числа. Вопросы — @kemal</code>",
               K.kb(*rows, K.back()))


@router.message(StateFilter(Ann.text), F.text)
async def announce_typed(msg: Message, state: FSMContext, xui: XUI) -> None:
    text = msg.text.strip()
    if len(text) > ANN_MAX:
        await msg.answer(f"⚠️ Слишком длинно: {len(text)} символов, можно до {ANN_MAX}. Напиши короче:",
                         reply_markup=K.kb(K.back()))
        return
    await state.update_data(ann=text)
    example = next((c.get("email") for c in await xui.clients() if c.get("email")), "siri")
    await msg.answer(f"📢 Так увидит клиент <b>{html.escape(example)}</b>:\n\n"
                     f"<blockquote>{ann_preview(text, example)}</blockquote>\n"
                     "Опубликовать для всех? Панель перезапустится на пару секунд, VPN не отключится.",
                     reply_markup=K.kb([B(text="✅ Опубликовать", callback_data="ann!"),
                                        B(text="✏️ Другой текст", callback_data="ann")],
                                       K.back("menu", "❌ Отмена")))


@router.callback_query(F.data == "ann!")
async def announce_do(cb: CallbackQuery, xui: XUI, state: FSMContext) -> None:
    text = (await state.get_data()).get("ann")
    if not text:
        await edit(cb, "⚠️ Текст потерялся — напиши его ещё раз", K.kb([B(text="📢 Объявление", callback_data="ann")]))
        return
    await state.clear()
    await publish_announce(xui, text)
    await edit(cb, "✅ Объявление опубликовано. Клиенты увидят его, когда Happ обновит подписку "
                   "(потянуть список вниз или само в течение 12 часов).", K.kb(K.back("menu", "🏠 Меню")))


@router.callback_query(F.data == "ann-?")
async def announce_clear_ask(cb: CallbackQuery, state: FSMContext) -> None:
    await state.clear()
    await edit(cb, "🗑 Убрать объявление у всех клиентов?", K.confirm("ann-", cancel_to="ann"))


@router.callback_query(F.data == "ann-!")
async def announce_clear(cb: CallbackQuery, xui: XUI) -> None:
    await publish_announce(xui, "")
    await edit(cb, "🗑 Объявление убрано.", K.kb(K.back("menu", "🏠 Меню")))


# ---------- устройства ----------

@router.callback_query(F.data.startswith("dev:"))
async def devices_ask(cb: CallbackQuery, xui: XUI) -> None:
    rid = rid_of(cb.data)
    c = await xui.client(rid)
    limit = c.get("limitHwid") or 0
    is_online = c["email"] in set(await xui.onlines())
    devs = await devices.hwids(xui, c["email"])
    used = sum(1 for d in devs if not d.get("blocked"))
    text = (f"📱 Устройства <b>{html.escape(c['email'])}</b>\n"
            f"Лимит телефонов: {limit or '♾'} · зарегистрировано: {used}\n\n"
            + await devices.block(xui, c["email"], online=is_online) + f"\n\n{devices.NOTE}")
    if limit and used > limit:
        text += (f"\n\n⚠️ Телефонов больше лимита: они зарегистрировались раньше. "
                 "Нажми на лишний телефон → 🗑 Убрать из подписки.")
    if devs:
        text += "\n\n⚙️ Нажми на устройство, чтобы убрать или заблокировать именно его."
    await edit(cb, clip(text + f"\n\n{LIMIT_HELP}\nСколько телефонов разрешить?"), K.devices_menu(rid, limit, devs))


# ---------- отключить одно устройство ----------

def hw_ids(data: str) -> tuple[int, int]:
    parts = data.split(":")
    return int(parts[1]), int(parts[2])


@router.callback_query(F.data.startswith("hw:"))
async def hwid_ask(cb: CallbackQuery, xui: XUI) -> None:
    rid, hid = hw_ids(cb.data)
    c = await xui.client(rid)
    d = await devices.find(xui, c["email"], hid)
    if d is None:
        await edit(cb, "⚠️ Устройство не найдено — обнови список", K.kb(K.back(f"dev:{rid}")))
        return
    text = f"{devices.device_line(d)}\nКлиент: <b>{html.escape(c['email'])}</b>\n\n"
    if d.get("blocked"):
        text += "🚫 Устройство заблокировано: подписку оно не получает."
    else:
        text += ("<b>🗑 Убрать из подписки</b> — освобождает место под лимитом. Подписку этот телефон "
                 "больше не получит, если места нет, а при обновлении Happ заменит сервер на нерабочий. "
                 "Если место свободно, телефон сможет зарегистрироваться снова — тогда лучше 🚫.\n\n"
                 "<b>🚫 Отключить</b> — устройству запрещается подписка, и клиенту выдаётся новый ключ (UUID). "
                 "Старый ключ сразу перестаёт работать, поэтому на этом устройстве VPN отключится.\n"
                 "⚠️ Остальным устройствам клиента нужно обновить подписку в Happ (потянуть список вниз), "
                 "иначе у них тоже пропадёт VPN. У кого ключ вставлен ссылкой vless://, тем нужна новая ссылка.\n\n"
                 "<b>Только запретить подписку</b> — без нового ключа. Устройство не сможет обновить подписку, "
                 "но <b>уже скачанный ключ продолжит работать</b>.")
    await edit(cb, text, K.hwid_menu(rid, hid, bool(d.get("blocked"))))


@router.callback_query(F.data.startswith("hwb!:"))
async def hwid_block(cb: CallbackQuery, xui: XUI) -> None:
    rid, hid = hw_ids(cb.data)
    rotate = cb.data.endswith(":1")
    c = await xui.client(rid)
    d = await devices.find(xui, c["email"], hid)
    if d is None:
        await edit(cb, "⚠️ Устройство не найдено — обнови список", K.kb(K.back(f"dev:{rid}")))
        return
    await xui.block_hwid(c["email"], hid, True)
    log.info("Заблокировано устройство %s (id %s) у %s", d.get("deviceModel"), hid, c["email"])
    if not rotate:
        await edit(cb, f"🚫 {devices.label(d)} заблокировано для подписки.\n"
                       "Уже скачанный ключ на нём продолжит работать.", K.kb(K.back(f"dev:{rid}")))
        return
    # Сначала запрет, потом новый ключ: иначе устройство успело бы скачать новый ключ
    await xui.update_client(c["email"], {"id": str(uuid.uuid4())})
    log.info("UUID изменён: %s", c["email"])
    await edit(cb, f"🚫 {devices.label(d)} отключено: подписка запрещена, ключ сменён.\n\n"
                   "Остальным устройствам клиента нужно обновить подписку в Happ (потянуть список вниз) — "
                   "Happ-ссылка у них та же.", K.kb(K.back(f"dev:{rid}")))


@router.callback_query(F.data.startswith("hwd!:"))
async def hwid_delete(cb: CallbackQuery, xui: XUI) -> None:
    rid, hid = hw_ids(cb.data)
    c = await xui.client(rid)
    d = await devices.find(xui, c["email"], hid)
    await xui.delete_hwid(c["email"], hid)
    log.info("Убрано из подписки устройство id %s у %s", hid, c["email"])
    await edit(cb, f"🗑 {devices.label(d) if d else 'Устройство'} убрано из подписки, место освободилось.",
               K.kb(K.back(f"dev:{rid}")))


@router.callback_query(F.data.startswith("hwu!:"))
async def hwid_unblock(cb: CallbackQuery, xui: XUI) -> None:
    rid, hid = hw_ids(cb.data)
    c = await xui.client(rid)
    await xui.block_hwid(c["email"], hid, False)
    log.info("Разблокировано устройство id %s у %s", hid, c["email"])
    d = await devices.find(xui, c["email"], hid)
    await edit(cb, f"✅ {devices.label(d) if d else 'Устройство'} разблокировано. "
                   "При следующем обновлении подписки оно снова получит ключ.", K.kb(K.back(f"dev:{rid}")))


@router.callback_query(F.data.startswith("dev!:"))
async def devices_do(cb: CallbackQuery, xui: XUI) -> None:
    _, rid, n = cb.data.split(":")
    rid, n = int(rid), int(n)
    c = await xui.client(rid)
    # limitIp работает только через fail2ban (он выключен) и банит IP — оставляем лимит только по телефонам
    await xui.update_client(c["email"], {"limitHwid": n, "limitIp": 0})
    log.info("Лимит телефонов %s: %s", c["email"], n)
    await render_card(cb, xui, rid, f"✅ Лимит телефонов: {n or '♾'}")


@router.callback_query(F.data == "ipcheck")  # кнопка из старых сообщений
async def ip_check(cb: CallbackQuery) -> None:
    await cb.answer("Лимит теперь считается по телефонам: 📋 Клиенты → клиент → 📱 Устройства", show_alert=True)


# ---------- смена UUID ----------

@router.callback_query(F.data.startswith("uuid?:"))
async def uuid_ask(cb: CallbackQuery, xui: XUI) -> None:
    rid = rid_of(cb.data)
    c = await xui.client(rid)
    await edit(cb, f"🔄 Сменить UUID у <b>{html.escape(c['email'])}</b>?\n"
                   "Старые ключи сразу перестанут работать. У кого подписка Happ — "
                   "обновят подписку и продолжат, у кого голый vless:// — отключатся.",
               K.confirm("uuid", str(rid), cancel_to=f"c:{rid}"))


@router.callback_query(F.data.startswith("uuid!:"))
async def uuid_do(cb: CallbackQuery, xui: XUI) -> None:
    rid = rid_of(cb.data)
    c = await xui.client(rid)
    await xui.update_client(c["email"], {"id": str(uuid.uuid4())})
    log.info("UUID изменён: %s", c["email"])
    await cb.answer("✅ UUID изменён")
    c = await xui.client(rid)
    await send_link(cb.message, xui, c, f"✅ <b>UUID сменён у {html.escape(c['email'])}</b>\n"
                                         "Happ-ссылка та же: в Happ достаточно обновить подписку. "
                                         "Старые ключи vless:// перестали работать.", True)


# ---------- сброс трафика ----------

@router.callback_query(F.data.startswith("rst?:"))
async def reset_ask(cb: CallbackQuery, xui: XUI) -> None:
    rid = rid_of(cb.data)
    c = await xui.client(rid)
    await edit(cb, f"♻️ Сбросить трафик у <b>{html.escape(c['email'])}</b>?",
               K.confirm("rst", str(rid), cancel_to=f"c:{rid}"))


@router.callback_query(F.data.startswith("rst!:"))
async def reset_do(cb: CallbackQuery, xui: XUI) -> None:
    rid = rid_of(cb.data)
    c = await xui.client(rid)
    await xui.reset_client_traffic(c["email"])
    await render_card(cb, xui, rid, "✅ Трафик сброшен")


# ---------- вкл / выкл ----------

@router.callback_query(F.data.startswith("tog?:"))
async def toggle_ask(cb: CallbackQuery, xui: XUI) -> None:
    rid = rid_of(cb.data)
    c = await xui.client(rid)
    act = "Выключить" if c.get("enable", True) else "Включить"
    await edit(cb, f"{act} <b>{html.escape(c['email'])}</b>?",
               K.confirm("tog", str(rid), cancel_to=f"c:{rid}"))


@router.callback_query(F.data.startswith("tog!:"))
async def toggle_do(cb: CallbackQuery, xui: XUI) -> None:
    rid = rid_of(cb.data)
    c = await xui.client(rid)
    await xui.update_client(c["email"], {"enable": not c.get("enable", True)})
    await render_card(cb, xui, rid)


# ---------- удаление ----------

@router.callback_query(F.data.startswith("del?:"))
async def delete_ask(cb: CallbackQuery, xui: XUI) -> None:
    rid = rid_of(cb.data)
    c = await xui.client(rid)
    await edit(cb, f"🗑 Удалить <b>{html.escape(c['email'])}</b> насовсем?\n"
                   "Ссылка перестанет работать, это нельзя отменить.",
               K.confirm("del", str(rid), cancel_to=f"c:{rid}"))


@router.callback_query(F.data.startswith("del!:"))
async def delete_do(cb: CallbackQuery, xui: XUI) -> None:
    c = await xui.client(rid_of(cb.data))
    await xui.delete_client(c["email"])
    log.info("Удалён клиент %s", c["email"])
    await edit(cb, f"🗑 Клиент <b>{html.escape(c['email'])}</b> удалён",
               K.kb(K.back("clients", "📋 К клиентам"), K.back("menu", "🏠 Меню")))


# ---------- сервер ----------

@router.callback_query(F.data == "status")
async def status(cb: CallbackQuery, xui: XUI) -> None:
    s = await xui.server_status()
    mem, disk, xr = s.get("mem", {}), s.get("disk", {}), s.get("xray", {})
    up_h = int(s.get("uptime", 0)) // 3600
    text = (
        "🖥 <b>Статус сервера</b>\n\n"
        f"CPU: {s.get('cpu', 0):.1f}%\n"
        f"RAM: {fmt_bytes(mem.get('current', 0))} / {fmt_bytes(mem.get('total', 0))}\n"
        f"Диск: {fmt_bytes(disk.get('current', 0))} / {fmt_bytes(disk.get('total', 0))}\n"
        f"Аптайм: {up_h // 24} д {up_h % 24} ч\n"
        f"Xray: {'🟢' if xr.get('state') == 'running' else '🔴'} "
        f"{xr.get('state', '?')} {xr.get('version', '')}"
    )
    await edit(cb, text, K.kb([B(text="🔄 Обновить", callback_data="status")], K.back()))


@router.callback_query(F.data == "restart?")
async def restart_ask(cb: CallbackQuery) -> None:
    await edit(cb, "🔁 Перезапустить Xray?\nВсе клиенты на пару секунд отключатся.",
               K.confirm("restart"))


@router.callback_query(F.data == "restart!")
async def restart_do(cb: CallbackQuery, xui: XUI) -> None:
    await xui.restart_xray()
    log.info("Xray перезапущен")
    await edit(cb, "✅ Xray перезапущен", K.kb(K.back()))
