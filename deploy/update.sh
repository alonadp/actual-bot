#!/usr/bin/env bash
# Раз в 2 минуты (таймер): новые коммиты в main -> установить, проверить, перезапустить.
# Не взлетело -> вернуть прошлую версию и написать в Telegram.
set -uo pipefail
cd "$(dirname "$0")/.."

notify() {
  local token chat
  token=$(grep -E '^BOT_TOKEN=' .env | cut -d= -f2-)
  chat=$(grep -E '^ADMIN_IDS=' .env | cut -d= -f2- | cut -d, -f1)
  [ -n "$token" ] && [ -n "$chat" ] && curl -s -o /dev/null "https://api.telegram.org/bot${token}/sendMessage" \
    --data-urlencode "chat_id=${chat}" --data-urlencode "text=$1" || true
}

git fetch -q origin main || exit 0
old=$(git rev-parse HEAD)
new=$(git rev-parse origin/main)
[ "$old" = "$new" ] && exit 0

# MCP-сервер ставится отдельно (setup-mcp.sh); если есть — обновляем вместе с ботом
mcp_restart() {
  systemctl is-enabled --quiet actual-mcp 2>/dev/null || return 0
  sudo systemctl restart actual-mcp && sleep 5 && systemctl is-active --quiet actual-mcp
}

echo "$(date '+%F %T') update ${old:0:7} -> ${new:0:7}"
git reset -q --hard "$new"
summary=$(git log -1 --format=%s "$new")

rollback() {
  git reset -q --hard "$old"
  venv/bin/pip install -q -r requirements.txt
  sudo systemctl restart actual-bot
  mcp_restart || true
  notify "⚠️ Обновление «${summary}» не встало ($1). Вернул прошлую версию, бот работает."
  exit 1
}

venv/bin/pip install -q -r requirements.txt || rollback "не установились библиотеки"
venv/bin/python -m py_compile app/*.py || rollback "ошибка в коде"
sudo systemctl restart actual-bot
sleep 15
systemctl is-active --quiet actual-bot || rollback "бот не запустился"
mcp_restart || notify "⚠️ Бот обновлён, но MCP-сервер не запустился: journalctl -u actual-mcp"
notify "✅ Актуал обновлён: ${summary}"
