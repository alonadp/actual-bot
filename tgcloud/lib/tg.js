import { api, kv } from 'sdk';
import { splitLong } from './format.js';

export const KB = {
  inline_keyboard: [
    [
      { text: 'Сегодня', callback_data: 'sum:today' },
      { text: 'Вчера', callback_data: 'sum:вчера' },
      { text: '7 дней', callback_data: 'sum:7d' },
      { text: '30 дней', callback_data: 'sum:30d' },
    ],
    [
      { text: '💡 Идеи на завтра', callback_data: 'ideas' },
      { text: '🔄 Синк', callback_data: 'sync' },
    ],
  ],
};

export async function send(chatId, text, keyboard = false) {
  const chunks = splitLong(text);
  for (let i = 0; i < chunks.length; i++) {
    await api.sendMessage({
      chat_id: chatId,
      text: chunks[i],
      link_preview_options: { is_disabled: true },
      ...(keyboard && i === chunks.length - 1 ? { reply_markup: KB } : {}),
    });
  }
}

export const ownerId = () => kv.get('owner_id');
