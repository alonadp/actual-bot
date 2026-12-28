# Актуал

Telegram-бот: собирает посты твоих каналов, делает сводки за любой период и подсказывает, что писать завтра. Всё управляется с телефона.

## Команды

- `/login` — подключить Telegram-аккаунт (один раз, прямо в боте)
- `/summary [период] [@канал]` — `today`, `вчера`, `7d`, `2w`, `1m`, `12h`, даты `2026-12-01 2026-12-14`
- `/ideas [@канал] [пожелание]` — 5 идей постов на завтра
- `/sync` — подтянуть новые посты сейчас
- `/channels` — каналы и сколько постов собрано

Каждое утро (`DAILY_HOUR`) бот сам присылает сводку за вчера и идеи на сегодня.

## Установка с телефона

1. **Бот**: @BotFather → `/newbot` → токен. Свой числовой id: @userinfobot.
2. **API_ID и API_HASH**: https://my.telegram.org → API development tools.
3. **Ключ Claude**: https://console.anthropic.com → API keys.
4. **Сервер**: в SSH-клиенте на телефоне (Termius) зайди на сервер и выполни:

   ```
   bash <(curl -fsSL https://raw.githubusercontent.com/alonadp/actual-bot/main/deploy/bootstrap.sh)
   ```

   Скрипт спросит токены, поставит всё и запустит бота как сервис.
5. **Аккаунт**: в Telegram открой бота → `/login` → номер → код (цифры через пробел: `1 2 3 4 5`) → пароль 2FA, если есть.

## Обновления

Сервер сам проверяет GitHub раз в 2 минуты. Запушил в `main` — через пару минут новая версия уже работает. Ключи и сессия лежат только на сервере (`/opt/actual-bot/.env` и `data/`), в GitHub их нет.

Логи: `sudo journalctl -u actual-bot -f`

## Безопасность

- Бот отвечает только `ADMIN_IDS`.
- Сессия аккаунта хранится в `data/session.txt` (права 600). Отозвать доступ можно в Telegram: Настройки → Устройства.
- Репозиторий публичный, потому что в нём нет ни одного секрета; сервер скачивает его без ключей.

## Claude (MCP-сервер)

Отдельный сервис `actual-mcp`: Claude читает историю и статистику, проверяет дубли и готовит черновики.
Публикует только бот по твоей кнопке (бот должен быть админом канала с правом постить).

### Установка (один раз)

1. A-запись домена (например `mcp.example.com`) на IP сервера. В Cloudflare — «серое облако» (DNS only).
2. На сервере: `bash /opt/actual-bot/deploy/setup-mcp.sh mcp.example.com`

Скрипт делает копию базы в `data/backups/`, ставит сервис и HTTPS (Nginx + Let's Encrypt;
если 80/443 уже держит Caddy, добавляет сайт в него).

### Подключение

1. Claude → Settings → Connectors → Add custom connector → URL `https://mcp.example.com/mcp`
   (поля Client ID / Secret пустые).
2. В боте: `/mcp_connect` (окно 10 минут), затем в Claude нажать Connect.
3. Сверить код на странице и в боте, выбрать «Чтение + черновики» или «Только чтение».

Отозвать все доступы: `/mcp_revoke`.

### Инструменты

Чтение: `get_channels`, `get_posts`, `search_posts`, `check_duplicate`, `get_analytics`,
`get_style`, `get_queue`, `get_sources`, `get_bot_status`.
Запись: `create_draft`, `update_draft`, `send_for_approval`, `save_freebie`, `add_source`.

Ограничения: только текстовые посты; 60 чтений и 10 записей в минуту; до 10 черновиков на подтверждении.
Список каналов берётся из `CHANNELS` при установке (после изменения запусти скрипт ещё раз).

Логи: `sudo journalctl -u actual-mcp -f`, журнал вызовов — таблица `audit` в `data/mcp/mcp.db`.

### Откат

1. `bash /opt/actual-bot/deploy/remove-mcp.sh`
2. На GitHub нажать Revert у слитого PR (или `git revert`) — сервер обновится сам.

База постов не менялась. Копии лежат в `data/backups/`; восстановление нужно только при повреждении:
`sudo systemctl stop actual-bot actual-mcp`, скопировать нужную копию в `data/actual.db`, запустить бота.
