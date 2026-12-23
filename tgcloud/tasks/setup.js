// Запускается только из деплоя (`tgcloud run`): кладёт секреты в kv и ставит меню команд.
import { api, kv } from 'sdk';

export default async function (input) {
  const ownerId = Number(input.ownerId);
  if (!Number.isSafeInteger(ownerId) || ownerId <= 0) throw new Error('ownerId должен быть числом');
  if (!input.anthropicKey) throw new Error('нет anthropicKey');
  await kv.set('owner_id', ownerId);
  await kv.set('anthropic_key', String(input.anthropicKey).trim());
  await api.setMyCommands({
    commands: [
      { command: 'summary', description: 'Сводка за период' },
      { command: 'ideas', description: 'Идеи постов на завтра' },
      { command: 'add', description: 'Подключить канал' },
      { command: 'channels', description: 'Подключённые каналы' },
      { command: 'sync', description: 'Подтянуть новые посты' },
      { command: 'help', description: 'Все команды' },
    ],
  });
  return 'ok';
}
