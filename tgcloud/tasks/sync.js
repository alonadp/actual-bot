import { syncAll } from '../lib/sync.js';
import { send } from '../lib/tg.js';

export default async function (input) {
  const { added, failed } = await syncAll();
  const warn = failed.length ? `\n⚠️ Не вышло:\n${failed.join('\n')}` : '';
  await send(input.chatId, `✅ Готово. Новых постов: ${added}${warn}`, true);
}
