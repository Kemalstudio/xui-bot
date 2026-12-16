"""Сборка vless:// ссылки и QR-кода из данных инбаунда."""
import io
from urllib.parse import quote, urlencode

import qrcode

from .xui import as_obj


def vless_link(inbound: dict, client: dict, host: str) -> str | None:
    if inbound.get("protocol") != "vless":
        return None
    ss = as_obj(inbound.get("streamSettings"))
    net = ss.get("network", "tcp")
    sec = ss.get("security", "none")
    p: dict[str, str] = {"type": net, "security": sec, "encryption": "none"}

    if sec == "reality":
        rs = ss.get("realitySettings", {})
        s = rs.get("settings", {})
        p.update(
            pbk=s.get("publicKey", ""),
            fp=s.get("fingerprint", "chrome"),
            sni=(rs.get("serverNames") or [""])[0],
            sid=(rs.get("shortIds") or [""])[0],
            spx=s.get("spiderX", "/"),
        )
    elif sec == "tls":
        ts = ss.get("tlsSettings", {})
        p["sni"] = ts.get("serverName", "")
        p["fp"] = ts.get("settings", {}).get("fingerprint", "")

    if net == "ws":
        ws = ss.get("wsSettings", {})
        p["path"] = ws.get("path", "/")
        p["host"] = ws.get("host", "") or ws.get("headers", {}).get("Host", "")
    elif net == "grpc":
        p["serviceName"] = ss.get("grpcSettings", {}).get("serviceName", "")
    elif net == "xhttp":
        xs = ss.get("xhttpSettings", {})
        p["path"] = xs.get("path", "/")
        p["host"] = xs.get("host", "")
        p["mode"] = xs.get("mode", "auto")

    if client.get("flow"):
        p["flow"] = client["flow"]

    query = urlencode({k: v for k, v in p.items() if v}, quote_via=quote)
    name = quote(client.get("email", ""))  # в приложении видно только имя клиента
    return f"vless://{client['id']}@{host}:{inbound['port']}?{query}#{name}"


def qr_png(text: str) -> bytes:
    buf = io.BytesIO()
    qrcode.make(text).save(buf, format="PNG")
    return buf.getvalue()
