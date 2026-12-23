import { ask } from './claude.js';
import { MAX_PROMPT_CHARS } from './config.js';
import { joinPosts, statsBlock } from './format.js';
import { fmtDate, local } from './periods.js';
import { getPosts, topPosts } from './store.js';

const SUMMARY_FORMAT =
  'Формат сводки:\n' +
  '🧭 О ЧЁМ ПИСАЛИ — 3–6 главных тем, по строке на тему, с датами\n' +
  '🔥 ЧТО ЗАШЛО — самые сильные посты и почему (просмотры/реакции)\n' +
  '🧊 ЧТО ПРОСЕЛО — если есть\n' +
  '📌 ВЫВОД — 1–2 предложения\n' +
  'Не длиннее 1800 символов.';

const WEEKDAYS = ['воскресенье', 'понедельник', 'вторник', 'среда', 'четверг', 'пятница', 'суббота'];
const DAY = 86400;

export async function buildSummary(ch, start, end, label) {
  const head = `━━ ${ch.title} · ${label} ━━`;
  const posts = await getPosts(ch.username, start, end);
  if (!posts.length) return `${head}\nПостов с текстом за период нет.`;

  const { text, used } = joinPosts(ch.username, posts, MAX_PROMPT_CHARS);
  const body = await ask(`Канал: ${ch.title}\nПериод: ${label}\n\n${SUMMARY_FORMAT}\n\nПосты:\n\n${text}`);
  const note = used < posts.length ? `\n(в разбор Claude вошли последние ${used} из ${posts.length})` : '';
  return `${head}\n${statsBlock(ch.username, posts)}${note}\n\n${body}`;
}

export async function buildIdeas(ch, focus, now = Math.floor(Date.now() / 1000)) {
  const recent = await getPosts(ch.username, now - 14 * DAY, now + 60, 40);
  if (!recent.length) return `━━ ${ch.title} ━━\nНет свежих постов для анализа. Попробуй /sync`;
  const top = await topPosts(ch.username, now - 90 * DAY, 15);

  const block = (posts) => joinPosts(ch.username, posts, MAX_PROMPT_CHARS / 2, 500).text;
  let prompt =
    `Канал: ${ch.title}\nСегодня: ${fmtDate(now)}, ${WEEKDAYS[local(now).weekday]} ` +
    `(пост пойдёт ${fmtDate(now + DAY)}, ${WEEKDAYS[local(now + DAY).weekday]})\n\n` +
    'Предложи 5 идей постов на ЗАВТРА. Для каждой:\n' +
    '• формат (текст / опрос / подборка / мем / разбор и т.п.)\n' +
    '• первая строка поста (крючок)\n' +
    '• суть в 1–2 строки\n' +
    '• почему должно зайти — со ссылкой на конкретные прошлые посты из данных\n' +
    'В конце блок ⚠️ НЕ ПОВТОРЯТЬ: темы, которые уже были в последние 7 дней.\n' +
    'Держи голос и тематику канала. Не длиннее 2200 символов.\n';
  if (focus) prompt += `\nПожелание автора: ${focus}\n`;
  prompt +=
    `\n=== ПОСЛЕДНИЕ ПОСТЫ (свежие) ===\n${block(recent)}` +
    `\n\n=== ЛУЧШИЕ ПОСТЫ ЗА ТРИ МЕСЯЦА (по просмотрам) ===\n${block(top)}`;

  return `━━ 💡 Идеи на завтра · ${ch.title} ━━\n${await ask(prompt)}`;
}
