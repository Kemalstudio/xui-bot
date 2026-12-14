"""Загрузка настроек из .env"""
import os
from dataclasses import dataclass

from dotenv import load_dotenv

load_dotenv()


def _required(name: str) -> str:
    value = os.getenv(name, "").strip()
    if not value:
        raise SystemExit(f"❌ В .env не задан {name}")
    return value


@dataclass(frozen=True)
class Config:
    bot_token: str
    admin_ids: frozenset[int]
    xui_url: str
    xui_api_token: str
    xui_verify_ssl: bool
    server_host: str
    sub_url: str


def load_config() -> Config:
    return Config(
        bot_token=_required("BOT_TOKEN"),
        admin_ids=frozenset(
            int(x) for x in _required("ADMIN_IDS").split(",") if x.strip()
        ),
        xui_url=_required("XUI_URL").rstrip("/"),
        xui_api_token=_required("XUI_API_TOKEN"),
        xui_verify_ssl=os.getenv("XUI_VERIFY_SSL", "false").lower() == "true",
        server_host=_required("SERVER_HOST"),
        sub_url=os.getenv("SUB_URL", "").strip().rstrip("/"),
    )
