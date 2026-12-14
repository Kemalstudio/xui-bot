"""Проверка, будет ли реально работать лимит устройств (limitIp) в 3x-ui v3.

Сам limitIp только записан в панели. Панель видит IP клиента и без fail2ban, но на
Linux блокирует лишние, только если установлен fail2ban с jail «3x-ipl» и это не
выключено через XUI_ENABLE_FAIL2BAN=false. Иначе устройств может быть сколько угодно.
При превышении остаётся самый новый IP, а более старые уходят в бан.
"""
import asyncio
import re
import shutil
from pathlib import Path

JAIL = Path("/etc/fail2ban/jail.d/3x-ipl.conf")
XUI_ENV_FILES = [Path("/etc/default/x-ui"), Path("/etc/sysconfig/x-ui"), Path("/etc/conf.d/x-ui")]


def _installed() -> bool:
    return bool(shutil.which("fail2ban-client")) or Path("/usr/bin/fail2ban-client").exists()


def _jail_enabled() -> bool:
    try:
        return bool(re.search(r"^\s*enabled\s*=\s*true", JAIL.read_text(errors="ignore"), re.M | re.I))
    except PermissionError:
        return True  # правило есть, просто боту его не прочитать
    except OSError:
        return False


def _switched_off() -> bool:
    """True, только если в настройках панели явно стоит XUI_ENABLE_FAIL2BAN не true."""
    for f in XUI_ENV_FILES:
        try:
            found = re.findall(r"^\s*(?:export\s+)?XUI_ENABLE_FAIL2BAN=[\"']?(\w*)", f.read_text(errors="ignore"), re.M)
        except OSError:
            continue  # файла нет или боту его не прочитать
        if found:
            return found[-1] != "true"
    return False


async def _running() -> bool:
    try:
        p = await asyncio.create_subprocess_exec(
            "systemctl", "is-active", "--quiet", "fail2ban",
            stdout=asyncio.subprocess.DEVNULL, stderr=asyncio.subprocess.DEVNULL)
        return await asyncio.wait_for(p.wait(), 5) == 0
    except (OSError, asyncio.TimeoutError):
        return False


async def checks() -> list[tuple[str, bool]]:
    return [
        ("fail2ban установлен", _installed()),
        ("fail2ban запущен", await _running()),
        ("правило 3x-ipl настроено", _jail_enabled()),
        ("лимит не выключен в настройках панели", not _switched_off()),
    ]


async def ready() -> bool:
    return all(ok for _, ok in await checks())


WARNING = ("⚠️ Лимит записан, но сервер его пока <b>не соблюдает</b>: не настроен fail2ban. "
           "Подробнее: Меню → 🛡 Проверка лимита")


async def report() -> str:
    items = await checks()
    text = "🛡 <b>Лимит устройств</b>\n\n" + "\n".join(f"{'✅' if ok else '❌'} {t}" for t, ok in items)
    if all(ok for _, ok in items):
        text += "\n\n✅ Всё настроено, лишние устройства блокируются."
    else:
        text += ("\n\n⚠️ <b>Сейчас лимит не работает.</b> Запусти на сервере от root:\n"
                 "<code>cd /opt/xui-bot &amp;&amp; bash deploy/install.sh</code>\n"
                 "и ответь <b>Y</b> на вопрос про лимит устройств.\n"
                 "Или вручную: <code>x-ui</code> → IP Limit Management → Install Fail2ban and configure IP Limit")
    return text + ("\n\nℹ️ Устройства считаются по IP:\n"
                   "• работает последнее подключившееся, старый IP банится (обычно на 30 мин);\n"
                   "• несколько телефонов в одном Wi-Fi считаются одним устройством;\n"
                   "• если телефон ушёл с Wi-Fi на мобильный интернет, адрес Wi-Fi тоже может попасть в бан.")


def format_ips(obj) -> list[str]:
    """Ответ /clients/ips: список строк или объектов с ip — в разных версиях по-разному."""
    out = []
    for x in obj if isinstance(obj, list) else []:
        ip = (x.get("ip") or x.get("IP")) if isinstance(x, dict) else x
        if ip and str(ip) not in out:
            out.append(str(ip))
    return out
