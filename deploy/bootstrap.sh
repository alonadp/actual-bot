#!/usr/bin/env bash
# Разовая установка на сервере. Запуск:
#   bash <(curl -fsSL https://raw.githubusercontent.com/alonadp/actual-bot/main/deploy/bootstrap.sh)
set -euo pipefail

REPO="${REPO:-https://github.com/alonadp/actual-bot.git}"
APP=/opt/actual-bot
ME=$(whoami)

sudo apt-get update -y
sudo apt-get install -y git python3-venv curl

sudo mkdir -p "$APP"
sudo chown "$ME" "$APP"
if [ ! -d "$APP/.git" ]; then
  git clone "$REPO" "$APP"
fi
cd "$APP"

ask() {
  local v
  read -r -p "$1: " v < /dev/tty
  printf '%s' "$v"
}

if [ ! -f .env ]; then
  echo "Заполни настройки (вставляй значения и жми Enter):"
  BOT_TOKEN=$(ask "BOT_TOKEN (из @BotFather)")
  ADMIN_IDS=$(ask "Твой числовой Telegram id (из @userinfobot)")
  API_ID=$(ask "API_ID (my.telegram.org)")
  API_HASH=$(ask "API_HASH (my.telegram.org)")
  CHANNELS=$(ask "Каналы через запятую, например @one,@two")
  ANTHROPIC_API_KEY=$(ask "ANTHROPIC_API_KEY")
  {
    printf 'BOT_TOKEN=%s\n' "$BOT_TOKEN"
    printf 'ADMIN_IDS=%s\n' "$ADMIN_IDS"
    printf 'API_ID=%s\n' "$API_ID"
    printf 'API_HASH=%s\n' "$API_HASH"
    printf 'CHANNELS=%s\n' "$CHANNELS"
    printf 'ANTHROPIC_API_KEY=%s\n' "$ANTHROPIC_API_KEY"
    printf 'MODEL=claude-sonnet-5-5\nTZ=Europe/Kyiv\nDAILY_HOUR=9\nSYNC_MINUTES=30\nDB_PATH=data/actual.db\n'
  } > .env
  chmod 600 .env
fi

[ -d venv ] || python3 -m venv venv
venv/bin/pip install -q --upgrade pip
venv/bin/pip install -q -r requirements.txt

for f in actual-bot.service actual-bot-update.service actual-bot-update.timer; do
  sed "s|__USER__|$ME|g" "deploy/$f" | sudo tee "/etc/systemd/system/$f" >/dev/null
done
chmod +x deploy/update.sh
sudo systemctl daemon-reload
sudo systemctl enable --now actual-bot actual-bot-update.timer
sleep 3
sudo systemctl --no-pager --lines=10 status actual-bot || true
echo
echo "Готово. Открой бота в Telegram и отправь /login"
