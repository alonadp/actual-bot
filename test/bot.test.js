import assert from 'node:assert/strict';
import { test } from 'node:test';
import { state } from 'sdk';
import { parsePage, count } from '../tgcloud/lib/parse.js';
import { parsePeriod, midnight } from '../tgcloud/lib/periods.js';
import { splitLong } from '../tgcloud/lib/format.js';
import { channelName } from '../tgcloud/lib/store.js';
import onMessage from '../tgcloud/handlers/message.js';
import backfillTask from '../tgcloud/tasks/backfill.js';
import summaryTask from '../tgcloud/tasks/summary.js';
import tickTask from '../tgcloud/tasks/tick.js';
import setupTask from '../tgcloud/tasks/setup.js';

const NOW = Math.floor(Date.now() / 1000);
const DAY = 86400;

// Упрощённая разметка t.me/s.
function post(id, date, text, views = '1.5K') {
  return `<div class="tgme_widget_message_wrap js-widget_message_wrap"><div class="tgme_widget_message js-widget_message" data-post="Demo/${id}">
<div class="tgme_widget_message_text js-message_reply_text">цитата</div>
<div class="tgme_widget_message_text js-message_text" dir="auto">${text}</div>
<div class="tgme_widget_message_reactions"><span class="tgme_reaction"><i class="emoji" style="x"><b>👍</b></i>12</span><span class="tgme_reaction"><tg-emoji emoji-id="1">x</tg-emoji>1.1K</span><span class="tgme_reaction tgme_reaction_paid"><i class="icon icon-telegram-stars"></i>2.08M</span></div>
<span class="tgme_widget_message_views">${views}</span>
<a class="tgme_widget_message_date"><time datetime="${new Date(date * 1000).toISOString()}" class="time">10:00</time></a></div></div>`;
}
const page = (posts) => `<meta property="og:title" content="Демо &amp; Ко"><div class="tgme_channel_info"></div>${posts.join('')}`;
const reply = (body, json) => ({ ok: true, status: 200, text: async () => body, json: async () => json });

const site = {
  '': page([post(3, NOW - 2 * DAY, 'третий'), post(4, NOW - 3600, 'четвёртый<br/>строка &quot;два&quot;')]),
  3: page([post(1, NOW - 40 * DAY, 'первый'), post(2, NOW - 20 * DAY, 'второй <div>вложенный</div> хвост')]),
};
const claudeCalls = [];
state.fetch = async (url, opts) => {
  if (url.startsWith('https://api.anthropic.com')) {
    claudeCalls.push(JSON.parse(opts.body));
    return reply('', { stop_reason: 'end_turn', content: [{ type: 'thinking' }, { type: 'text', text: 'СВОДКА' }] });
  }
  return reply(site[new URL(url).searchParams.get('before') || ''] ?? page([]));
};

test('разбор страницы', () => {
  const p = parsePage(site['']);
  assert.equal(p.title, 'Демо & Ко');
  assert.equal(p.minId, 3);
  assert.equal(p.posts[1].text, 'четвёртый\nстрока "два"');
  assert.equal(p.posts[1].views, 1500);
  assert.equal(p.posts[1].reactions, 1112);
  assert.equal(parsePage(site[3]).posts[1].text, 'второй вложенный хвост');
  assert.equal(parsePage('<html>профиль</html>'), null);
  assert.equal(count('2.3M'), 2300000);
});

test('периоды и переход на летнее время', () => {
  const now = Date.parse('2026-12-15T21:00:00Z') / 1000; // 23:00 по Киеву
  const y = parsePeriod('вчера', now);
  assert.equal(new Date(y.start * 1000).toISOString(), '2026-12-13T22:00:00.000Z');
  assert.equal(y.end - y.start, DAY);
  assert.equal(parsePeriod('2н', now).end - parsePeriod('2н', now).start, 14 * DAY);
  const r = parsePeriod('2026-12-03 01.12.2026', now);
  assert.equal(r.end - r.start, 3 * DAY);
  assert.equal(r.label, '01.12.2026 – 03.12.2026');
  assert.equal(midnight(2026, 3, 30) - midnight(2026, 3, 29), DAY - 3600);
  assert.throws(() => parsePeriod('абракадабра', now));
  assert.throws(() => parsePeriod('31.02.2026', now));
});

test('мелочи', () => {
  assert.equal(channelName('https://t.me/s/Demo_1'), 'demo_1');
  assert.equal(channelName('@demo/../x'), null);
  assert.deepEqual(splitLong('a'.repeat(9)+'\nbb', 4), ['aaaa', 'aaaa', 'a\nbb']);
});

test('путь целиком: настройка, /add, история, /summary, утренний запуск', async () => {
  const say = (text, from = 7) => onMessage({ chat: { id: from, type: 'private' }, from: { id: from }, text });

  await say('/start');
  assert.match(state.sent.at(-1).text, /id: 7/);
  await setupTask({ ownerId: '7', anthropicKey: 'test-key' });

  const before = state.sent.length;
  await say('/add @Demo', 8);
  assert.equal(state.sent.length, before, 'чужим бот не отвечает');

  await say('/add @Demo');
  const job = state.queued.shift();
  assert.deepEqual(job.input, { chatId: 7, channel: 'demo', before: 3 });
  await backfillTask(job.input);
  assert.match(state.sent.at(-1).text, /загружена/);
  await say('/channels');
  assert.match(state.sent.at(-1).text, /4 постов/);

  await say('/summary 30d');
  const summary = state.queued.shift();
  await summaryTask(summary.input, { task: { name: 'summary' } });
  assert.match(state.sent.at(-1).text, /Постов: 3[\s\S]*СВОДКА/);
  assert.ok(state.sent.at(-1).reply_markup);
  assert.match(claudeCalls.at(-1).messages[0].content, /четвёртый/);

  // Пост удалён из канала — после синка его нет и в базе.
  site[''] = page([post(2, NOW - 20 * DAY, 'второй'), post(4, NOW - 3600, 'четвёртый', '2K')]);
  const nineKyiv = Date.parse('2030-01-10T07:05:00Z') / 1000;
  state.queued.length = 0;
  await tickTask({ now: nineKyiv });
  await tickTask({ now: nineKyiv + 1800 });
  assert.deepEqual(state.queued.map((q) => q.name), ['summary', 'ideas'], 'сводка один раз в день');

  await tickTask({});
  await say('/channels');
  assert.match(state.sent.at(-1).text, /3 постов/);

  await say('/remove demo');
  assert.match(state.sent.at(-1).text, /Отключил/);
});
