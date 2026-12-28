#!/usr/bin/env bash
# Разовая установка MCP-сервера:  bash /opt/actual-bot/deploy/setup-mcp.sh mcp.example.com
set -euo pipefail

DOMAIN="${1:-}"
APP=/opt/actual-bot
PORT=8765
ME=$(whoami)
die() { echo "❌ $*" >&2; exit 1; }

[[ "$DOMAIN" =~ ^[A-Za-z0-9]([A-Za-z0-9-]*\.)+[A-Za-z]{2,}$ ]] || die "Укажи домен: setup-mcp.sh mcp.example.com"
cd "$APP" || die "Нет $APP: сначала deploy/bootstrap.sh"
[ -f .env ] && [ -f app/mcp_server.py ] || die "Нет .env или кода MCP (обновление из main ещё не пришло?)"

val() { grep -E "^$1=" .env | head -1 | cut -d= -f2- | tr -d "\"'\\r" || true; }
DB_PATH=$(val DB_PATH); DB_PATH=${DB_PATH:-data/actual.db}
CHANNELS=$(val CHANNELS)
TZV=$(val TZ); TZV=${TZV:-Europe/Kyiv}
[ -n "$CHANNELS" ] || die "В .env пустой CHANNELS"

getent hosts "$DOMAIN" >/dev/null || die "DNS: $DOMAIN не резолвится. Добавь A-запись на IP сервера."

echo "▶ Резервная копия базы"
mkdir -p data/backups && chmod 700 data/backups
if [ -f "$DB_PATH" ]; then
  out="data/backups/actual-$(TZ=Europe/Kyiv date +%Y%m%d-%H%M%S).db"
  python3 - "$DB_PATH" "$out" <<'PY'
import sqlite3, sys
src, dst = sqlite3.connect(sys.argv[1]), sqlite3.connect(sys.argv[2])
src.backup(dst)
assert dst.execute("PRAGMA integrity_check").fetchone()[0] == "ok"
PY
  chmod 600 "$out"; echo "  $out"
else
  echo "  базы ещё нет"
fi

echo "▶ Зависимости и настройки"
venv/bin/pip install -q -r requirements.txt
mkdir -p "$(dirname "$DB_PATH")/mcp"; chmod 700 "$(dirname "$DB_PATH")/mcp"
[ "$(dirname "$DB_PATH")" = data ] || die "Нестандартный DB_PATH: поправь пути в deploy/actual-mcp.service"
printf 'MCP_PUBLIC_URL=https://%s\nMCP_CHANNELS=%s\nMCP_PORT=%s\nDB_PATH=%s\nTZ=%s\n' \
  "$DOMAIN" "$CHANNELS" "$PORT" "$DB_PATH" "$TZV" | sudo tee /etc/actual-mcp.env >/dev/null
sudo chmod 600 /etc/actual-mcp.env

sed "s|__USER__|$ME|g" deploy/actual-mcp.service | sudo tee /etc/systemd/system/actual-mcp.service >/dev/null
sudo systemctl daemon-reload
sudo systemctl restart actual-bot
sudo systemctl enable actual-mcp
sudo systemctl restart actual-mcp
for _ in $(seq 20); do curl -fsS "http://127.0.0.1:$PORT/healthz" >/dev/null 2>&1 && break; sleep 1; done
curl -fsS "http://127.0.0.1:$PORT/healthz" >/dev/null || die "MCP не запустился: journalctl -u actual-mcp -n 50"

echo "▶ HTTPS"
listeners=$(sudo ss -ltnp '( sport = :80 or sport = :443 )')
if grep -q '"caddy"' <<<"$listeners"; then
  # 80/443 уже держит Caddy (другой проект): добавляем сайт в него, nginx не ставим
  CF=/etc/caddy/Caddyfile
  if ! sudo grep -qF "$DOMAIN" "$CF"; then
    bak="$CF.bak-$(date +%s)"; sudo cp "$CF" "$bak"
    printf '\n%s {\n\trequest_body {\n\t\tmax_size 64KB\n\t}\n\treverse_proxy 127.0.0.1:%s\n}\n' "$DOMAIN" "$PORT" | sudo tee -a "$CF" >/dev/null
    if ! { sudo caddy validate --config "$CF" --adapter caddyfile && sudo systemctl reload caddy; }; then
      sudo cp "$bak" "$CF"; sudo systemctl reload caddy; die "Caddy не принял конфиг, вернула старый"
    fi
  fi
elif grep -q 'users:' <<<"$listeners" && ! grep -q '"nginx"' <<<"$listeners"; then
  die "80/443 занят другим веб-сервером: $listeners"
else
  sudo apt-get update -y && sudo apt-get install -y nginx certbot python3-certbot-nginx
  CONF=/etc/nginx/sites-available/actual-mcp
  if [ ! -f "$CONF" ]; then
    sed "s|__DOMAIN__|$DOMAIN|g; s|__PORT__|$PORT|g" deploy/nginx-mcp.conf | sudo tee "$CONF" >/dev/null
  fi
  sudo ln -sf "$CONF" /etc/nginx/sites-enabled/actual-mcp
  sudo nginx -t && sudo systemctl reload-or-restart nginx
  if sudo ufw status 2>/dev/null | grep -q "Status: active"; then sudo ufw allow 80/tcp; sudo ufw allow 443/tcp; fi
  sudo certbot --nginx -d "$DOMAIN" --redirect --agree-tos --register-unsafely-without-email -n
fi

echo "▶ Проверка"
for _ in $(seq 30); do curl -fsS "https://$DOMAIN/healthz" >/dev/null 2>&1 && break; sleep 2; done
curl -fsS "https://$DOMAIN/healthz" >/dev/null || die "https://$DOMAIN не отвечает (DNS / облако Cloudflare / firewall)"
code=$(curl -s -o /dev/null -w '%{http_code}' -X POST "https://$DOMAIN/mcp")
[ "$code" = 401 ] || die "Без токена ожидался 401, пришёл $code"
systemctl is-active --quiet actual-bot || die "Бот не работает: journalctl -u actual-bot -n 50"
echo "✅ URL для Claude: https://$DOMAIN/mcp   (сначала /mcp_connect в боте)"
