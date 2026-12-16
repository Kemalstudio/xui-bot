"""Клиент для API панели 3x-ui v3.x.

С версии 3.x панель:
  * требует CSRF-токен для POST-запросов по cookie-сессии, поэтому бот ходит
    по API-токену (заголовок Authorization: Bearer ...) — для него CSRF не нужен;
  * отдаёт settings / streamSettings инбаунда как JSON-объекты, а не строки;
  * держит клиентов отдельной сущностью: /panel/api/clients/*.
"""
import json
import logging
from typing import Any
from urllib.parse import quote

import httpx

log = logging.getLogger(__name__)

API = "/panel/api"


class XUIError(Exception):
    pass


class XUI:
    def __init__(self, base_url: str, api_token: str, verify_ssl: bool):
        self.base = base_url.rstrip("/")
        self.http = httpx.AsyncClient(
            verify=verify_ssl,
            timeout=20,
            headers={"Authorization": f"Bearer {api_token}", "Accept": "application/json"},
        )

    async def close(self) -> None:
        await self.http.aclose()

    # ---------- базовое ----------

    async def _call(self, method: str, path: str, **kwargs) -> Any:
        r = await self.http.request(method, f"{self.base}{API}{path}", **kwargs)
        if r.status_code == 401:
            raise XUIError("Панель отклонила API-токен (401). Проверь XUI_API_TOKEN в .env")
        if r.status_code == 404:
            raise XUIError(f"Не найдено: {path} (404). Проверь XUI_URL — нужен секретный путь панели")
        try:
            data = r.json()
        except ValueError:
            raise XUIError(f"Панель ответила не JSON (HTTP {r.status_code}) на {path}")
        if not isinstance(data, dict) or not data.get("success"):
            msg = data.get("msg") if isinstance(data, dict) else None
            raise XUIError(msg or f"Панель вернула ошибку на {path}")
        return data.get("obj")

    # ---------- инбаунды и клиенты ----------

    async def inbounds(self) -> list[dict]:
        return await self._call("GET", "/inbounds/list") or []

    async def onlines(self) -> list[str]:
        return await self._call("POST", "/clients/onlines") or []

    async def clients(self) -> list[dict]:
        """Все клиенты: id записи, email, uuid, flow, лимиты, inboundIds, traffic{up,down}."""
        return await self._call("GET", "/clients/list") or []

    async def client(self, rid: int) -> dict:
        for c in await self.clients():
            if c.get("id") == rid:
                return c
        raise XUIError("Клиент не найден — обнови список")

    async def add_client(self, client: dict, inbound_ids: list[int]) -> None:
        await self._call("POST", "/clients/add", json={"client": client, "inboundIds": inbound_ids})

    async def delete_client(self, email: str) -> None:
        await self._call("POST", f"/clients/del/{_q(email)}")

    async def happ_link(self, rid: int) -> str:
        try:
            obj = await self._call("POST", f"/clients/happLink/{rid}") or {}
        except XUIError as e:
            raise XUIError(
                "Панель не выдала Happ-ссылку. Нужно в панели включить подписку и "
                "«Зашифрованные ссылки Happ» (настройка happLinkEnable), и открыть порт подписки (2096). "
                f"Ответ панели: {e}"
            )
        return obj.get("encryptedLink", "")

    async def update_client(self, email: str, fields: dict) -> None:
        """Частичное обновление: передаём только меняемые поля, остальные панель сохранит."""
        await self._call("POST", f"/clients/update/{_q(email)}", json=fields)

    async def client_hwids(self, email: str) -> Any:
        """Устройства, обновлявшие подписку: модель, ОС, приложение, firstSeen/lastSeen (мс)."""
        return await self._call("POST", f"/clients/hwids/{_q(email)}")

    async def block_hwid(self, email: str, hwid_id: int, blocked: bool) -> None:
        """Запрет устройству получать подписку. Уже скачанный ключ он НЕ отзывает."""
        await self._call("POST", f"/clients/hwids/{_q(email)}/{hwid_id}/block", json={"blocked": blocked})

    async def delete_hwid(self, email: str, hwid_id: int) -> None:
        """Убрать телефон из подписки: освобождает место под лимитом. Заблокированный сначала разблокировать."""
        await self._call("DELETE", f"/clients/hwids/{_q(email)}/{hwid_id}")

    async def client_ips(self, email: str) -> Any:
        return await self._call("POST", f"/clients/ips/{_q(email)}")

    async def reset_client_traffic(self, email: str) -> None:
        await self._call("POST", f"/clients/resetTraffic/{_q(email)}")

    # ---------- сервер ----------

    async def server_status(self) -> dict:
        return await self._call("GET", "/server/status") or {}

    async def restart_xray(self) -> None:
        await self._call("POST", "/server/restartXrayService")

    # ---------- настройки панели ----------

    async def settings(self) -> dict:
        """Все настройки. Секреты (токены, пароли) панель сюда не отдаёт и при сохранении не трогает."""
        return await self._call("POST", "/setting/all") or {}

    async def set_setting(self, key: str, value: Any) -> None:
        """Панель сохраняет настройки только целиком: берём все, меняем одну, отправляем обратно."""
        obj = await self.settings()
        if key not in obj:
            raise XUIError(f"В панели нет настройки {key}")
        obj[key] = value
        await self._call("POST", "/setting/update", json=obj)

    async def restart_panel(self) -> None:
        """Перезапуск веб-части панели (Xray и подключения клиентов не трогает)."""
        await self._call("POST", "/setting/restartPanel")


# ---------- хелперы для разбора данных ----------

def _q(email: str) -> str:
    return quote(email, safe="")  # email идёт в путь URL


def as_obj(value: Any) -> dict:
    """settings/streamSettings: в 3.x это объект, в старых версиях — JSON-строка."""
    if isinstance(value, dict):
        return value
    if isinstance(value, str) and value.strip():
        try:
            parsed = json.loads(value)
            return parsed if isinstance(parsed, dict) else {}
        except ValueError:
            return {}
    return {}


def clients_of(inbound: dict) -> list[dict]:
    return as_obj(inbound.get("settings")).get("clients", []) or []


def stats_of(inbound: dict, email: str) -> dict:
    for s in inbound.get("clientStats") or []:
        if s.get("email") == email:
            return s
    return {}
