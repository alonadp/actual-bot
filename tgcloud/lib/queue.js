// Обработка очереди каналов: один канал за запуск задачи, потом следующий.
import { tasks } from 'sdk';
import { UserError } from './periods.js';
import { listChannels } from './store.js';
import { send } from './tg.js';

export async function perChannel(input, ctx, build) {
  const [username, ...rest] = input.queue;
  const ch = (await listChannels()).find((c) => c.username === username);
  if (ch) {
    try {
      await send(input.chatId, await build(ch), rest.length === 0);
    } catch (e) {
      console.error(e);
      const why = e instanceof UserError ? e.message : `Ошибка: ${e.message}`;
      await send(input.chatId, `${ch.title}: ${why}`, rest.length === 0);
    }
  }
  if (rest.length) await tasks.enqueue(ctx.task.name, { ...input, queue: rest });
}
