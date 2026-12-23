import { runCommand } from '../lib/commands.js';
import { ownerId, send } from '../lib/tg.js';

export default async function (message) {
  if (message.chat.type !== 'private') return;
  const owner = await ownerId();
  if (!owner) {
    await send(message.chat.id, `Бот ещё не настроен. Твой Telegram id: ${message.from.id}`);
    return;
  }
  if (message.from.id !== owner) return;

  const m = (message.text || '').match(/^\/(\w+)(?:@\w+)?(?:\s+([\s\S]*))?$/);
  if (m) await runCommand(message.chat.id, m[1].toLowerCase(), (m[2] || '').trim());
}
