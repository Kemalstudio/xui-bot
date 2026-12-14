"""Мастер создания клиента: имя → инбаунд → трафик → срок → отсчёт → устройства → готово."""
import html
import re
import secrets
import string
import time
import uuid

from aiogram import F, Router
from aiogram.filters import Command
from aiogram.fsm.context import FSMContext
from aiogram.fsm.state import State, StatesGroup
from aiogram.types import CallbackQuery, Message
from aiogram.types import InlineKeyboardButton as B

from . import iplimit
from . import keyboards as K
from .config import Config
from .handlers import client_links, edit
from .limits import DAY_MS, GB
from .xui import XUI, as_obj

router = Router()

NAME_RE = re.compile(r"^[A-Za-z0-9_.-]{2,32}$")
CANCEL = [B(text="❌ Отмена", callback_data="nc:cancel")]

TRAFFIC = [10, 30, 50, 100, 200, 500]
DAYS = [("1 день", 1), ("7 дней", 7), ("17 дней", 17), ("3 недели", 21),
        ("1 месяц", 30), ("2 месяца", 60), ("3 месяца", 90), ("100 дней", 100)]
DEVICES = [1, 2, 3, 5]


class New(StatesGroup):
    name = State()
    gb = State()
    days = State()


def summary(d: dict) -> str:
    gb = f"{d['gb']} ГБ" if d.get("gb") else "♾ безлимит"
    if not d.get("days"):
        term = "♾ бессрочно"
    else:
        term = f"{d['days']} дн." + (" с первого подключения" if d.get("first_use") else " с сегодня")
    return (f"👤 Имя: <b>{html.escape(d.get('name', '?'))}</b>\n"
            f"📡 Инбаунд: {html.escape(d.get('ib_name', '?'))}\n"
            f"📦 Трафик: {gb}\n"
            f"⏳ Срок: {term}\n"
            f"📱 Устройств: {d.get('ip') or '♾'}")


async def ask(target: CallbackQuery | Message, text: str, markup) -> None:
    if isinstance(target, CallbackQuery):
        await edit(target, text, markup)
    else:
        await target.answer(text, reply_markup=markup)


# ---------- 1. имя ----------

@router.callback_query(F.data == "nc:start")
async def start(cb: CallbackQuery, state: FSMContext) -> None:
    await state.clear()
    await state.set_state(New.name)
    await edit(cb, "➕ <b>Новый клиент</b>\n\n1️⃣ Напиши имя клиента сообщением\n"
                   "(латиница, цифры, <code>- _ .</code>, например <code>mama-phone</code>)",
               K.kb([B(text="🎲 Сгенерировать имя", callback_data="nc:rand")], CANCEL))


async def take_name(target, state: FSMContext, xui: XUI, name: str) -> None:
    if not NAME_RE.match(name):
        await ask(target, "⚠️ Только латиница, цифры и <code>- _ .</code>, 2–32 символа. Попробуй ещё:",
                  K.kb(CANCEL))
        return
    if any(c.get("email", "").lower() == name.lower() for c in await xui.clients()):
        await ask(target, f"⚠️ Имя <b>{html.escape(name)}</b> уже занято. Напиши другое:", K.kb(CANCEL))
        return
    await state.update_data(name=name)
    await step_inbound(target, state, xui)


@router.message(New.name, F.text)
async def name_typed(msg: Message, state: FSMContext, xui: XUI) -> None:
    await take_name(msg, state, xui, msg.text.strip())


@router.callback_query(F.data == "nc:rand")
async def name_random(cb: CallbackQuery, state: FSMContext, xui: XUI) -> None:
    name = "user-" + "".join(secrets.choice(string.ascii_lowercase + string.digits) for _ in range(5))
    await take_name(cb, state, xui, name)


# ---------- 2. инбаунд ----------

def flow_for(ib: dict) -> str:
    ss = as_obj(ib.get("streamSettings"))
    if (ib.get("protocol") == "vless" and ss.get("network", "tcp") in ("tcp", "raw")
            and ss.get("security") in ("reality", "tls")):
        return "xtls-rprx-vision"
    return ""


async def step_inbound(target, state: FSMContext, xui: XUI) -> None:
    ibs = [ib for ib in await xui.inbounds() if ib.get("enable", True)]
    if not ibs:
        await ask(target, "⚠️ Нет включённых инбаундов — сначала создай его в панели.", K.main_menu())
        await state.clear()
        return
    if len(ibs) == 1:
        await pick_inbound(target, state, ibs[0])
        return
    btns = [[B(text=f"{ib.get('remark') or ib['protocol']} · {ib['port']}", callback_data=f"nc:ib:{ib['id']}")]
            for ib in ibs]
    await ask(target, "2️⃣ Выбери инбаунд:", K.kb(*btns, CANCEL))


@router.callback_query(F.data.startswith("nc:ib:"))
async def inbound_chosen(cb: CallbackQuery, state: FSMContext, xui: XUI) -> None:
    ib_id = int(cb.data.split(":")[2])
    ib = next((i for i in await xui.inbounds() if i["id"] == ib_id), None)
    if ib is None:
        await edit(cb, "⚠️ Инбаунд не найден", K.main_menu())
        return
    await pick_inbound(cb, state, ib)


async def pick_inbound(target, state: FSMContext, ib: dict) -> None:
    await state.update_data(ib_id=ib["id"], ib_name=f"{ib.get('remark') or ib['protocol']} · {ib['port']}",
                            flow=flow_for(ib))
    await step_traffic(target, state)


# ---------- 3. трафик ----------

async def step_traffic(target, state: FSMContext) -> None:
    await state.set_state(None)
    btns = [B(text=f"{g} ГБ", callback_data=f"nc:gb:{g}") for g in TRAFFIC]
    await ask(target, "3️⃣ Лимит трафика:",
              K.kb(*K.grid(btns, 3),
                   [B(text="♾ Безлимит", callback_data="nc:gb:0"),
                    B(text="✏️ Своё", callback_data="nc:gb:custom")], CANCEL))


@router.callback_query(F.data == "nc:gb:custom")
async def gb_custom(cb: CallbackQuery, state: FSMContext) -> None:
    await state.set_state(New.gb)
    await edit(cb, "✏️ Напиши лимит в ГБ числом (например <code>75</code>):", K.kb(CANCEL))


@router.message(New.gb, F.text)
async def gb_typed(msg: Message, state: FSMContext) -> None:
    t = msg.text.strip()
    if not t.isdigit() or not 1 <= int(t) <= 100_000:
        await msg.answer("⚠️ Нужно целое число от 1 до 100000:", reply_markup=K.kb(CANCEL))
        return
    await state.update_data(gb=int(t))
    await step_days(msg, state)


@router.callback_query(F.data.startswith("nc:gb:"))
async def gb_chosen(cb: CallbackQuery, state: FSMContext) -> None:
    await state.update_data(gb=int(cb.data.split(":")[2]))
    await step_days(cb, state)


# ---------- 4. срок ----------

async def step_days(target, state: FSMContext) -> None:
    await state.set_state(None)
    btns = [B(text=t, callback_data=f"nc:d:{d}") for t, d in DAYS]
    await ask(target, "4️⃣ Срок действия:",
              K.kb(*K.grid(btns, 4),
                   [B(text="♾ Бессрочно", callback_data="nc:d:0"),
                    B(text="✏️ Своё", callback_data="nc:d:custom")], CANCEL))


@router.callback_query(F.data == "nc:d:custom")
async def days_custom(cb: CallbackQuery, state: FSMContext) -> None:
    await state.set_state(New.days)
    await edit(cb, "✏️ Напиши срок в днях числом (например <code>45</code>):", K.kb(CANCEL))


@router.message(New.days, F.text)
async def days_typed(msg: Message, state: FSMContext) -> None:
    t = msg.text.strip()
    if not t.isdigit() or not 1 <= int(t) <= 3650:
        await msg.answer("⚠️ Нужно целое число от 1 до 3650:", reply_markup=K.kb(CANCEL))
        return
    await state.update_data(days=int(t))
    await step_start(msg, state)


@router.callback_query(F.data.startswith("nc:d:"))
async def days_chosen(cb: CallbackQuery, state: FSMContext) -> None:
    days = int(cb.data.split(":")[2])
    await state.update_data(days=days)
    if days:
        await step_start(cb, state)
    else:
        await state.update_data(first_use=False)
        await step_devices(cb, state)


async def step_start(target, state: FSMContext) -> None:
    await state.set_state(None)
    await ask(target, "⏱ Откуда считать срок?",
              K.kb([B(text="📅 С сегодня", callback_data="nc:fu:0"),
                    B(text="🔌 С первого подключения", callback_data="nc:fu:1")], CANCEL))


@router.callback_query(F.data.startswith("nc:fu:"))
async def start_chosen(cb: CallbackQuery, state: FSMContext) -> None:
    await state.update_data(first_use=cb.data.endswith("1"))
    await step_devices(cb, state)


# ---------- 5. устройства ----------

async def step_devices(target, state: FSMContext) -> None:
    btns = [B(text=str(n), callback_data=f"nc:ip:{n}") for n in DEVICES]
    await ask(target, "5️⃣ Сколько устройств одновременно (лимит IP)?",
              K.kb(btns, [B(text="♾ Без лимита", callback_data="nc:ip:0")], CANCEL))


@router.callback_query(F.data.startswith("nc:ip:"))
async def ip_chosen(cb: CallbackQuery, state: FSMContext) -> None:
    await state.update_data(ip=int(cb.data.split(":")[2]))
    d = await state.get_data()
    await edit(cb, f"📋 <b>Проверь данные</b>\n\n{summary(d)}",
               K.kb([B(text="✅ Создать", callback_data="nc:ok")],
                    [B(text="✏️ Изменить лимиты", callback_data="nc:edit"), *CANCEL]))


@router.callback_query(F.data == "nc:edit")
async def edit_limits(cb: CallbackQuery, state: FSMContext) -> None:
    await step_traffic(cb, state)


# ---------- создание ----------

def build_client(d: dict) -> dict:
    days = d.get("days", 0)
    if not days:
        expiry = 0
    elif d.get("first_use"):
        expiry = -days * DAY_MS  # отрицательное = отсчёт с первого подключения
    else:
        expiry = int(time.time() * 1000) + days * DAY_MS
    alphabet = string.ascii_lowercase + string.digits
    client = {
        "id": str(uuid.uuid4()),
        "email": d["name"],
        "subId": "".join(secrets.choice(alphabet) for _ in range(16)),
        "totalGB": d.get("gb", 0) * GB,
        "expiryTime": expiry,
        "limitIp": d.get("ip", 0),
        "enable": True,
        "comment": "created by telegram bot",
    }
    if d.get("flow"):
        client["flow"] = d["flow"]
    return client


@router.callback_query(F.data == "nc:ok")
async def create(cb: CallbackQuery, state: FSMContext, xui: XUI, cfg: Config) -> None:
    d = await state.get_data()
    if "name" not in d or "ib_id" not in d:
        await state.clear()
        await edit(cb, "⚠️ Данные мастера потерялись (бот перезапускался?). Начни заново.", K.main_menu())
        return
    await xui.add_client(build_client(d), [d["ib_id"]])
    await state.clear()
    c = next(x for x in await xui.clients() if x.get("email") == d["name"])
    links = await client_links(xui, c, cfg)
    text = f"✅ <b>Клиент создан</b>\n\n{summary(d)}"
    if cfg.sub_url and c.get("subId"):
        text += ("\n\n📥 <b>Подписка для Happ</b> (покажет остаток ГБ и срок):\n"
                 f"<code>{cfg.sub_url}/{c['subId']}</code>")
    if d.get("ip") and not await iplimit.ready():
        text += f"\n\n{iplimit.WARNING}"
    if links:
        text += f"\n\n🔗 Ссылка (нажми, чтобы скопировать):\n<code>{html.escape(links[0])}</code>"
    await edit(cb, text, K.kb(
        [B(text="📷 QR-код", callback_data=f"qr:{c['id']}"),
         B(text="🔐 Happ-ссылка", callback_data=f"happ:{c['id']}")],
        [B(text="👤 Карточка", callback_data=f"c:{c['id']}"),
         B(text="🏠 Меню", callback_data="menu")],
    ))


# ---------- отмена ----------

@router.callback_query(F.data == "nc:cancel")
async def cancel_cb(cb: CallbackQuery, state: FSMContext) -> None:
    await state.clear()
    await edit(cb, "❌ Создание отменено.\n\n🛡 <b>Панель 3x-ui</b>", K.main_menu())


@router.message(Command("cancel"))
async def cancel_cmd(msg: Message, state: FSMContext) -> None:
    await state.clear()
    await msg.answer("❌ Отменено.", reply_markup=K.main_menu())
