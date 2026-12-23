import { fetch, kv } from 'sdk';
import { MODEL } from './config.js';
import { UserError } from './periods.js';

const SYSTEM =
  'Ты — редактор-аналитик Telegram-канала. Пишешь по-русски, коротко и по делу, ' +
  'без воды и комплиментов. Только обычный текст: никакого markdown ' +
  '(без **, __, #, `), структуру делай эмодзи-маркерами и пустыми строками. ' +
  'Не выдумывай факты и цифры: опирайся только на присланные посты.';

export async function ask(prompt) {
  const key = await kv.get('anthropic_key');
  if (!key) throw new UserError('Не задан ключ Claude: добавь секрет ANTHROPIC_API_KEY и запусти деплой.');

  const res = await fetch('https://api.anthropic.com/v1/messages', {
    method: 'POST',
    headers: {
      'content-type': 'application/json',
      'x-api-key': key,
      'anthropic-version': '2023-06-01',
      'anthropic-beta': 'server-side-fallback-2026-07-01',
    },
    body: JSON.stringify({
      model: MODEL,
      max_tokens: 16000, // вместе с рассуждениями модели
      output_config: { effort: 'medium' },
      fallbacks: 'default',
      system: SYSTEM,
      messages: [{ role: 'user', content: prompt }],
    }),
  });
  const data = await res.json();
  if (!res.ok) throw new Error(`Claude API ${res.status}: ${data.error?.message || 'ошибка'}`);
  if (data.stop_reason === 'refusal') throw new UserError('Claude отказался обрабатывать эти посты.');

  const text = data.content.filter((b) => b.type === 'text').map((b) => b.text).join('').trim();
  if (!text) throw new Error(`Claude вернул пустой ответ (${data.stop_reason})`);
  return data.stop_reason === 'max_tokens' ? `${text}\n\n(ответ обрезан по длине)` : text;
}
