// Разбор публичной веб-ленты https://t.me/s/<канал>.

const ENTITIES = { amp: '&', lt: '<', gt: '>', quot: '"', apos: "'", nbsp: ' ' };

export function decode(s) {
  return s.replace(/&(#x?[0-9a-f]+|[a-z]+);/gi, (all, e) => {
    if (e[0] !== '#') return ENTITIES[e.toLowerCase()] ?? all;
    const code = e[1] === 'x' || e[1] === 'X' ? parseInt(e.slice(2), 16) : Number(e.slice(1));
    return code <= 0x10ffff ? String.fromCodePoint(code) : all;
  });
}

function toText(html) {
  return decode(html.replace(/<br\s*\/?>/gi, '\n').replace(/<[^>]+>/g, '')).trim();
}

// "1.2K" -> 1200
export function count(s) {
  const m = String(s ?? '').trim().match(/^([\d.]+)\s*([KM]?)$/i);
  if (!m) return 0;
  const mult = { '': 1, K: 1000, M: 1000000 }[m[2].toUpperCase()];
  return Math.round(Number(m[1]) * mult) || 0;
}

// Содержимое <div>, открывающий тег которого начинается в позиции at.
function divBody(html, at) {
  const open = html.indexOf('>', at) + 1;
  const tag = /<(\/?)div\b[^>]*>/g;
  tag.lastIndex = open;
  let depth = 1;
  let m;
  while ((m = tag.exec(html))) {
    depth += m[1] ? -1 : 1;
    if (depth === 0) return html.slice(open, m.index);
  }
  return html.slice(open);
}

function mediaLabel(block) {
  if (block.includes('tgme_widget_message_poll')) return 'poll';
  if (block.includes('tgme_widget_message_video')) return 'video';
  if (block.includes('tgme_widget_message_photo')) return 'photo';
  if (block.includes('tgme_widget_message_document')) return 'file';
  return null;
}

function parseBlock(block) {
  const id = block.match(/data-post="[^"\/]+\/(\d+)"/);
  const time = block.match(/<time[^>]*datetime="([^"]+)"[^>]*class="time"/) || block.match(/<time[^>]*datetime="([^"]+)"/);
  if (!id || !time || block.includes('service_message')) return null;

  const textAt = block.search(/<div class="tgme_widget_message_text js-message_text/);
  let text = textAt >= 0 ? toText(divBody(block, textAt)) : '';
  const poll = block.match(/tgme_widget_message_poll_question"[^>]*>([\s\S]*?)<\/div>/);
  if (poll) text = `${text}\nОпрос: ${toText(poll[1])}`.trim();

  const views = block.match(/tgme_widget_message_views">([^<]+)</);
  let reactions = 0;
  // Платные реакции (tgme_reaction_paid) — это звёзды, а не люди, их не считаем.
  for (const r of block.matchAll(/<span class="tgme_reaction"[^>]*>([\s\S]*?)<\/span>/g)) {
    reactions += count(r[1].replace(/<(i|tg-emoji)\b[\s\S]*?<\/\1>/g, '').replace(/<[^>]+>/g, ''));
  }

  return {
    msgId: Number(id[1]),
    date: Math.floor(Date.parse(time[1]) / 1000),
    text,
    views: count(views?.[1]),
    reactions,
    media: mediaLabel(block),
  };
}

// { title, posts (по возрастанию id), minId } или null, если это не лента канала.
export function parsePage(html) {
  const title = html.match(/<meta property="og:title" content="([^"]*)"/);
  const blocks = html.split(/(?=<div class="tgme_widget_message_wrap)/).slice(1);
  if (!blocks.length && !html.includes('tgme_channel_info')) return null;

  const posts = [];
  const ids = [];
  for (const block of blocks) {
    const id = block.match(/data-post="[^"\/]+\/(\d+)"/);
    if (id) ids.push(Number(id[1]));
    const post = parseBlock(block);
    if (post) posts.push(post);
  }
  posts.sort((a, b) => a.msgId - b.msgId);
  return {
    title: title ? decode(title[1]) : '',
    posts,
    ids,
    minId: ids.length ? Math.min(...ids) : null,
  };
}
