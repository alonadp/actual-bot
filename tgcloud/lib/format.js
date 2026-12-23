import { fmtDateTime } from './periods.js';

export const link = (channel, p) => `https://t.me/${channel}/${p.msgId}`;

export function firstLine(text, n = 70) {
  const line = text.trim().split('\n', 1)[0];
  return line.length <= n ? line : `${line.slice(0, n - 1)}…`;
}

export function fmtPost(channel, p, limit = 700) {
  let text = p.text.trim();
  if (text.length > limit) text = `${text.slice(0, limit)}…`;
  return `[${fmtDateTime(p.date)}] 👁${p.views} ❤${p.reactions}\n${text}\n${link(channel, p)}`;
}

// Склеивает самые новые посты в пределах budget символов.
export function joinPosts(channel, posts, budget, limit = 700) {
  const out = [];
  let size = 0;
  for (let i = posts.length - 1; i >= 0; i--) {
    const s = fmtPost(channel, posts[i], limit);
    if (out.length && size + s.length > budget) break;
    out.unshift(s);
    size += s.length + 2;
  }
  return { text: out.join('\n\n'), used: out.length };
}

export function statsBlock(channel, posts) {
  const views = posts.reduce((s, p) => s + p.views, 0);
  const reactions = posts.reduce((s, p) => s + p.reactions, 0);
  const top = [...posts].sort((a, b) => b.views - a.views).slice(0, 3);
  return [
    `📊 Постов: ${posts.length} · просмотров: ${views} (в среднем ${Math.floor(views / posts.length)}) · реакций: ${reactions}`,
    '🏆 Топ по просмотрам:',
    ...top.map((p) => `  ${p.views} — ${firstLine(p.text)}\n  ${link(channel, p)}`),
  ].join('\n');
}

export function splitLong(text, max = 4000) {
  const chunks = [];
  let cur = '';
  for (let line of text.split('\n')) {
    while (line.length > max) {
      if (cur) chunks.push(cur);
      cur = '';
      chunks.push(line.slice(0, max));
      line = line.slice(max);
    }
    if (cur && cur.length + line.length + 1 > max) {
      chunks.push(cur);
      cur = '';
    }
    cur += cur ? `\n${line}` : line;
  }
  if (cur.trim()) chunks.push(cur);
  return chunks;
}
