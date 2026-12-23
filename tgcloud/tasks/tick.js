// Каждые 30 минут: синк, а в DAILY_HOUR по Киеву — утренняя сводка и идеи.
import { kv, tasks } from 'sdk';
import { DAILY_HOUR } from '../lib/config.js';
import { fmtDate, local, parsePeriod } from '../lib/periods.js';
import { listChannels } from '../lib/store.js';
import { syncAll } from '../lib/sync.js';
import { ownerId } from '../lib/tg.js';

export default async function (input) {
  const now = input.now ?? Math.floor(Date.now() / 1000);
  await syncAll(now);

  const chatId = await ownerId();
  if (!chatId || local(now).hour !== DAILY_HOUR) return;
  const queue = (await listChannels()).map((c) => c.username);
  if (!queue.length) return;
  if (!(await kv.add(`daily:${fmtDate(now)}`, 1, { ttl: 2 * 86400 }))) return;

  await tasks.enqueue('summary', { chatId, queue, ...parsePeriod('вчера', now) });
  await tasks.enqueue('ideas', { chatId, queue, focus: '' }, { delay: 60 });
}
