import { tasks } from 'sdk';
import { fmtDate, fmtDateTime, parsePeriod, UserError } from './periods.js';
import { addChannel, channelName, fetchPage, listChannels, pickChannels, removeChannel, savePosts } from './store.js';
import { KB, send } from './tg.js';

export const HELP =
  'Актуал — сводки по твоим каналам и идеи постов.\n\n' +
  '/add @канал — подключить открытый канал\n' +
  '/remove @канал — отключить\n' +
  '/summary [период] [@канал] — сводка. Периоды: today, вчера, 7d, 2w, 1m, ' +
  'или даты: 2026-12-01 2026-12-14\n' +
  '/ideas [@канал] [пожелание] — что писать завтра\n' +
  '/sync — подтянуть новые посты сейчас\n' +
  '/channels — подключённые каналы\n\n' +
  'Фильтр по каналу: @часть_названия или юзернейма.';

// '@anti 7d' -> ['anti', '7d']
export function splitFilter(args) {
  let filter = null;
  const rest = [];
  for (const tok of (args || '').split(/\s+/).filter(Boolean)) {
    if (tok.startsWith('@') && tok.length > 1 && filter === null) filter = tok.slice(1).toLowerCase();
    else rest.push(tok);
  }
  return [filter, rest.join(' ')];
}

async function queueFor(chatId, filter) {
  const chans = pickChannels(await listChannels(), filter);
  if (!chans.length) {
    await send(chatId, 'Каналы не найдены. Добавить: /add @канал, список: /channels');
    return null;
  }
  return chans.map((c) => c.username);
}

const COMMANDS = {
  async start(chatId) {
    await send(chatId, HELP, true);
  },
  async help(chatId) {
    await send(chatId, HELP, true);
  },
  async add(chatId, args) {
    const username = channelName(args);
    if (!username) throw new UserError('Напиши так: /add @канал');
    const page = await fetchPage(username);
    await addChannel(username, page.title);
    await savePosts(username, page.posts);
    if (page.minId > 1) await tasks.enqueue('backfill', { chatId, channel: username, before: page.minId });
    await send(chatId, `✅ Добавил «${page.title || username}». Историю за год загружаю в фоне. Прогресс: /channels`, true);
  },
  async remove(chatId, args) {
    const username = channelName(args);
    const removed = username && (await removeChannel(username));
    await send(chatId, removed ? `Отключил @${username}` : 'Такого канала нет. Список: /channels');
  },
  async channels(chatId) {
    const lines = (await listChannels()).map(
      (c) => `• ${c.title} (@${c.username}): ${c.n} постов, последний ${c.last ? `${fmtDate(c.last)} ${fmtDateTime(c.last).slice(6)}` : '—'}`,
    );
    await send(chatId, lines.join('\n') || 'Каналов нет. Добавить: /add @канал');
  },
  async summary(chatId, args) {
    const [filter, rest] = splitFilter(args);
    const period = parsePeriod(rest);
    const queue = await queueFor(chatId, filter);
    if (!queue) return;
    await send(chatId, '⏳ Собираю сводку…');
    await tasks.enqueue('summary', { chatId, queue, ...period });
  },
  async ideas(chatId, args) {
    const [filter, focus] = splitFilter(args);
    const queue = await queueFor(chatId, filter);
    if (!queue) return;
    await send(chatId, '⏳ Думаю над идеями…');
    await tasks.enqueue('ideas', { chatId, queue, focus });
  },
  async sync(chatId) {
    await send(chatId, '⏳ Синхронизирую…');
    await tasks.enqueue('sync', { chatId });
  },
};

export async function runCommand(chatId, name, args) {
  const command = Object.hasOwn(COMMANDS, name) ? COMMANDS[name] : null;
  if (!command) return send(chatId, 'Не знаю такую команду. /help', false);
  try {
    await command(chatId, args);
  } catch (e) {
    if (!(e instanceof UserError)) console.error(e);
    await send(chatId, e instanceof UserError ? e.message : `Ошибка: ${e.message}`);
  }
}
