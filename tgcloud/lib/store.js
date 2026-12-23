import { db, fetch } from 'sdk';
import { parsePage } from './parse.js';
import { UserError } from './periods.js';

export function channelName(ref) {
  const m = String(ref || '').trim().match(/^(?:https?:\/\/)?(?:t\.me\/(?:s\/)?|@)?([A-Za-z][A-Za-z0-9_]{3,31})\/?$/);
  return m ? m[1].toLowerCase() : null;
}

export async function fetchPage(username, before) {
  const url = `https://t.me/s/${username}${before ? `?before=${before}` : ''}`;
  const res = await fetch(url, { headers: { 'User-Agent': 'Mozilla/5.0' } });
  if (!res.ok) throw new Error(`t.me ответил ${res.status}`);
  const page = parsePage(await res.text());
  if (!page) throw new UserError(`@${username}: нет публичной ленты. Подходят только открытые каналы.`);
  return page;
}

export async function listChannels() {
  return db.all(
    'SELECT c.username, c.title, COUNT(p.msg_id) AS n, MAX(p.date) AS last ' +
      'FROM channels c LEFT JOIN posts p ON p.channel = c.username ' +
      'GROUP BY c.username ORDER BY c.title',
  );
}

export function pickChannels(channels, filter) {
  if (!filter) return channels;
  return channels.filter((c) => c.title.toLowerCase().includes(filter) || c.username.includes(filter));
}

export async function addChannel(username, title) {
  await db.run(
    'INSERT INTO channels (username, title) VALUES (:u, :t) ON CONFLICT (username) DO UPDATE SET title = excluded.title',
    { ':u': username, ':t': title || username },
  );
}

export async function removeChannel(username) {
  await db.run('DELETE FROM posts WHERE channel = :u', { ':u': username });
  const res = await db.run('DELETE FROM channels WHERE username = :u', { ':u': username });
  return res.rowsAffected > 0;
}

export async function savePosts(channel, posts) {
  for (const p of posts) {
    await db.run(
      'INSERT INTO posts (channel, msg_id, date, text, views, reactions, media) ' +
        'VALUES (:c, :id, :date, :text, :views, :reactions, :media) ' +
        'ON CONFLICT (channel, msg_id) DO UPDATE SET text = excluded.text, ' +
        'views = excluded.views, reactions = excluded.reactions, media = excluded.media',
      {
        ':c': channel, ':id': p.msgId, ':date': p.date, ':text': p.text,
        ':views': p.views, ':reactions': p.reactions, ':media': p.media,
      },
    );
  }
}

// Посты с текстом за [start, end), не больше limit самых новых, по возрастанию даты.
export async function getPosts(channel, start, end, limit = 2000) {
  const rows = await db.all(
    'SELECT msg_id AS msgId, date, text, views, reactions FROM posts ' +
      "WHERE channel = :c AND date >= :s AND date < :e AND text <> '' ORDER BY date DESC LIMIT :l",
    { ':c': channel, ':s': start, ':e': end, ':l': limit },
  );
  return rows.reverse();
}

export async function topPosts(channel, since, limit) {
  return db.all(
    'SELECT msg_id AS msgId, date, text, views, reactions FROM posts ' +
      "WHERE channel = :c AND date >= :s AND text <> '' ORDER BY views DESC LIMIT :l",
    { ':c': channel, ':s': since, ':l': limit },
  );
}

async function newestId(channel) {
  const row = await db.get('SELECT COALESCE(MAX(msg_id), 0) AS id FROM posts WHERE channel = :c', { ':c': channel });
  return row.id;
}

// Свежие страницы: новые посты и актуальные цифры за REFRESH_DAYS. Удалённые посты убираются.
export async function syncChannel(username, since, maxPages = 15) {
  const known = await newestId(username);
  let before = null;
  let added = 0;
  for (let i = 0; i < maxPages; i++) {
    const page = await fetchPage(username, before);
    if (page.minId === null) break;
    added += page.posts.filter((p) => p.msgId > known).length;
    await savePosts(username, page.posts);

    const present = page.ids.map(Number).join(',');
    const upper = before ? `AND msg_id < ${Number(before)}` : '';
    await db.run(
      `DELETE FROM posts WHERE channel = :c AND date >= :s AND msg_id >= ${Number(page.minId)} ${upper} ` +
        `AND msg_id NOT IN (${present})`,
      { ':c': username, ':s': since },
    );

    const oldest = page.posts[0]?.date;
    // Идём дальше, пока не догнали и окно обновления, и последний известный пост.
    if (page.minId <= 1 || (oldest < since && page.minId <= known)) break;
    if (known === 0 && oldest < since) break;
    before = page.minId;
  }
  return added;
}

// Порция старой истории. Возвращает before для следующей порции или null.
export async function backfill(username, before, cutoff, maxPages = 8) {
  for (let i = 0; i < maxPages; i++) {
    const page = await fetchPage(username, before);
    await savePosts(username, page.posts);
    const done =
      page.minId === null || page.minId <= 1 || (before && page.minId >= before) ||
      (page.posts.length && page.posts[0].date < cutoff);
    if (done) return null;
    before = page.minId;
  }
  return before;
}
