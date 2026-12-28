#!/usr/bin/env bash
# Отключить MCP (черновики и база остаются). Бот продолжает работать.
set -euo pipefail
sudo systemctl disable --now actual-mcp || true
sudo rm -f /etc/systemd/system/actual-mcp.service /etc/actual-mcp.env /etc/nginx/sites-enabled/actual-mcp
sudo systemctl daemon-reload
if systemctl is-active --quiet nginx; then sudo nginx -t && sudo systemctl reload nginx; fi
if [ -f /etc/caddy/Caddyfile ]; then echo "Caddy: убери блок домена MCP из /etc/caddy/Caddyfile и сделай: sudo systemctl reload caddy"; fi
echo "MCP отключён."
