import { tasks } from 'sdk';
import { HISTORY_DAYS } from '../lib/config.js';
import { backfill, listChannels } from '../lib/store.js';
import { send } from '../lib/tg.js';

export default async function (input) {
  const ch = (await listChannels()).find((c) => c.username === input.channel);
  if (!ch) return; // канал отключили, пока шла загрузка
  try {
    const cutoff = Math.floor(Date.now() / 1000) - HISTORY_DAYS * 86400;
    const before = await backfill(input.channel, input.before, cutoff);
    if (before) await tasks.enqueue('backfill', { ...input, before });
    else await send(input.chatId, `📚 История @${input.channel} загружена.`);
  } catch (e) {
    console.error(e);
    await send(input.chatId, `⚠️ История @${input.channel} загружена не вся: ${e.message}\nПовторить: /add @${input.channel}`);
  }
}
