import { api } from 'sdk';
import { runCommand } from '../lib/commands.js';
import { ownerId } from '../lib/tg.js';

export default async function (query) {
  if (query.from.id !== (await ownerId()) || !query.message) return;
  await api.answerCallbackQuery({ callback_query_id: query.id });
  const data = query.data || '';
  const chatId = query.message.chat.id;
  if (data.startsWith('sum:')) await runCommand(chatId, 'summary', data.slice(4));
  else if (data === 'ideas' || data === 'sync') await runCommand(chatId, data, '');
}
