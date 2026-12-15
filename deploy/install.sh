#!/usr/bin/env bash
# Установка / переустановка xui-bot на сервере с 3x-ui v3.x.
# Запуск (из папки бота):  sudo bash deploy/install.sh
set -euo pipefail

APP_DIR=/opt/xui-bot
XUI_BIN=/usr/local/x-ui/x-ui
SRC_DIR="$(cd "$(dirname "$0")/.." && pwd)"

[ "$(id -u)" -eq 0 ] || { echo "Запусти через sudo/root"; exit 1; }
[ -x "$XUI_BIN" ] || { echo "Не найден $XUI_BIN — сначала установи 3x-ui"; exit 1; }

echo "==> Пакеты"
apt-get update -qq
apt-get install -y -qq python3-venv >/dev/null

echo "==> Пользователь xuibot"
id xuibot >/dev/null 2>&1 || useradd --system --no-create-home --shell /usr/sbin/nologin xuibot

echo "==> Файлы в $APP_DIR"
mkdir -p "$APP_DIR"
if [ "$SRC_DIR" != "$APP_DIR" ]; then
  cp -r "$SRC_DIR"/main.py "$SRC_DIR"/bot "$SRC_DIR"/deploy "$SRC_DIR"/requirements.txt "$SRC_DIR"/.env.example "$APP_DIR"/
fi
cd "$APP_DIR"

echo "==> Python-окружение"
[ -d .venv ] || python3 -m venv .venv
.venv/bin/pip install -q --upgrade pip
.venv/bin/pip install -q -r requirements.txt

echo "==> Справочник моделей телефонов (код SM-S921B -> Samsung Galaxy S24)"
mkdir -p data
if curl -fsS --max-time 120 -o data/devices.csv.tmp https://storage.googleapis.com/play_public/supported_devices.csv \
   && .venv/bin/python deploy/build_models.py data/devices.csv.tmp data/models.tsv; then
  :
else
  echo "Не удалось обновить справочник — бот покажет коды моделей"
fi
rm -f data/devices.csv.tmp

if [ ! -f .env ]; then
  echo "==> Настройка .env"
  # Порт и секретный путь панели берём из самой панели
  SETTINGS="$("$XUI_BIN" setting -show true 2>/dev/null || true)"
  PORT="$(echo "$SETTINGS" | awk -F': *' 'tolower($1) ~ /^port/ {print $2; exit}')"
  BASE="$(echo "$SETTINGS" | awk -F': *' 'tolower($1) ~ /webbasepath/ {print $2; exit}' | sed 's#^/##; s#/$##')"
  read -rp "Порт панели [${PORT:-?}]: " in; PORT="${in:-$PORT}"
  read -rp "WebBasePath панели [${BASE:-?}]: " in; BASE="${in:-$BASE}"
  [ -n "$PORT" ] && [ -n "$BASE" ] || { echo "Нужны порт и путь панели"; exit 1; }

  IP_GUESS="$(curl -4 -s --max-time 5 https://api.ipify.org || hostname -I | awk '{print $1}')"
  read -rp "Публичный IP сервера для ссылок [${IP_GUESS}]: " in; HOST="${in:-$IP_GUESS}"
  BOT_TOKEN=""; while [ -z "$BOT_TOKEN" ]; do read -rp "BOT_TOKEN от @BotFather: " BOT_TOKEN; done
  ADMIN_IDS=""; while ! [[ "$ADMIN_IDS" =~ ^[0-9]+(,[0-9]+)*$ ]]; do read -rp "Твой Telegram ID (цифры, через запятую): " ADMIN_IDS; done

  echo "==> Создаю API-токен панели для бота (на экран не выводится)"
  API_TOKEN="$("$XUI_BIN" setting -getApiToken -tokenName xui-bot -tokenScope admin | awk '/apiToken:/ {print $2}' | tail -1)"
  [ -n "$API_TOKEN" ] || { echo "Не удалось создать API-токен — создай вручную в панели (Настройки -> API Tokens)"; exit 1; }

  umask 027
  cat > .env <<EOF
BOT_TOKEN=${BOT_TOKEN}
ADMIN_IDS=${ADMIN_IDS}
XUI_URL=http://127.0.0.1:${PORT}/${BASE}
XUI_API_TOKEN=${API_TOKEN}
XUI_VERIFY_SSL=false
SERVER_HOST=${HOST}
SUB_URL=
EOF
else
  echo "==> .env уже есть — не трогаю (удали его, чтобы настроить заново)"
fi

chown -R root:xuibot "$APP_DIR"
# Группа xuibot должна читать код (r) и заходить в папки (X), остальные — ничего
chmod -R u=rwX,g=rX,o= "$APP_DIR"
chmod 640 "$APP_DIR/.env"

# --- Лимит устройств: панель блокирует лишние IP только через fail2ban (jail 3x-ipl) ---
XUI_SH=/usr/bin/x-ui
XUI_ENV=/etc/default/x-ui
iplimit_ready() {
  ! grep -qs '^XUI_ENABLE_FAIL2BAN=false' "$XUI_ENV" && fail2ban-client status 3x-ipl >/dev/null 2>&1
}
echo "==> Лимит устройств (fail2ban)"
if iplimit_ready; then
  echo "Уже настроен"
elif ! grep -qs 'setup_fail2ban_for_lifecycle()' "$XUI_SH"; then
  echo "Включи вручную: x-ui -> IP Limit Management -> Install Fail2ban and configure IP Limit"
else
  echo "Без fail2ban лимит устройств не соблюдается. Старые IP сверх лимита будут баниться на этом сервере"
  echo "(обычно на 30 минут). Для включения панель перезапустится, клиенты ненадолго отключатся."
  ans=n; read -rp "Включить? [Y/n]: " ans || ans=n
  if [[ "${ans:-y}" =~ ^[YyДд] ]]; then
    # Значение false в файле панели важнее переменной окружения, поэтому меняем его
    if [ -f "$XUI_ENV" ]; then sed -i 's/^XUI_ENABLE_FAIL2BAN=.*/XUI_ENABLE_FAIL2BAN=true/' "$XUI_ENV"; fi
    # umask 022: иначе бот (пользователь xuibot) не сможет прочитать правило и проверить его
    (umask 022; DEBIAN_FRONTEND=noninteractive XUI_ENABLE_FAIL2BAN=true bash "$XUI_SH" setup-fail2ban install </dev/null) || true
    systemctl restart x-ui || true
    if iplimit_ready; then
      echo "Лимит устройств включён"
    else
      echo "ВНИМАНИЕ: не удалось. Включи вручную: x-ui -> IP Limit Management -> Install Fail2ban and configure IP Limit"
    fi
  else
    echo "Пропущено: лимит устройств работать не будет"
  fi
fi

echo "==> systemd-сервис"
cp deploy/xui-bot.service /etc/systemd/system/xui-bot.service
systemctl daemon-reload
systemctl enable --now xui-bot
systemctl restart xui-bot
sleep 3
systemctl --no-pager --lines=15 status xui-bot || true
echo
echo "Готово. Напиши боту /start. Логи: journalctl -u xui-bot -f"
