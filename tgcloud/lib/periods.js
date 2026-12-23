// Всё время в unix-секундах. Часовой пояс — Киев (правила ЕС), без Intl.
const DAY = 86400;

export const HELP_PERIOD =
  'Не понял период. Примеры: today, вчера, 7d, 2w, 1m, 12h, 2026-12-01 2026-12-14, 01.12.2026';

export class UserError extends Error {}

function lastSunday(year, month) {
  const last = new Date(Date.UTC(year, month + 1, 0));
  return Date.UTC(year, month, last.getUTCDate() - last.getUTCDay(), 1) / 1000;
}

export function offset(ts) {
  const year = new Date(ts * 1000).getUTCFullYear();
  return ts >= lastSunday(year, 2) && ts < lastSunday(year, 9) ? 3 * 3600 : 2 * 3600;
}

export function local(ts) {
  const d = new Date((ts + offset(ts)) * 1000);
  return {
    year: d.getUTCFullYear(),
    month: d.getUTCMonth() + 1,
    day: d.getUTCDate(),
    hour: d.getUTCHours(),
    minute: d.getUTCMinutes(),
    weekday: d.getUTCDay(),
  };
}

// Местная полночь. day может выходить за границы месяца.
export function midnight(year, month, day) {
  const guess = Date.UTC(year, month - 1, day) / 1000;
  return guess - offset(guess - 3 * 3600);
}

const pad = (n) => String(n).padStart(2, '0');

export function fmtDate(ts) {
  const l = local(ts);
  return `${pad(l.day)}.${pad(l.month)}.${l.year}`;
}

export function fmtDateTime(ts) {
  const l = local(ts);
  return `${pad(l.day)}.${pad(l.month)} ${pad(l.hour)}:${pad(l.minute)}`;
}

function parseDate(s) {
  let y, m, d, x;
  if ((x = s.match(/^(\d{4})-(\d{1,2})-(\d{1,2})$/))) [, y, m, d] = x.map(Number);
  else if ((x = s.match(/^(\d{1,2})\.(\d{1,2})\.(\d{2}|\d{4})$/))) {
    [, d, m, y] = x.map(Number);
    if (y < 100) y += 2000;
  } else throw new UserError(HELP_PERIOD);
  const check = new Date(Date.UTC(y, m - 1, d));
  if (check.getUTCMonth() !== m - 1 || check.getUTCDate() !== d) throw new UserError(HELP_PERIOD);
  return { y, m, d };
}

// Возвращает { start, end, label }, end не включается.
export function parsePeriod(arg, now = Math.floor(Date.now() / 1000)) {
  let a = (arg || '').trim().toLowerCase();
  const t = local(now);
  const today = midnight(t.year, t.month, t.day);

  if (a === '' || a === 'week' || a === 'неделя') a = '7d';
  if (a === 'today' || a === 'сегодня') return { start: today, end: now, label: 'сегодня' };
  if (a === 'yesterday' || a === 'вчера') {
    return { start: midnight(t.year, t.month, t.day - 1), end: today, label: 'вчера' };
  }

  const rel = a.match(/^(\d+)\s*([a-zа-я]+)$/);
  if (rel) {
    const unit = { h: 3600, ч: 3600, d: DAY, д: DAY, w: 7 * DAY, н: 7 * DAY, m: 30 * DAY, м: 30 * DAY }[rel[2][0]];
    if (!unit) throw new UserError(HELP_PERIOD);
    return { start: now - Number(rel[1]) * unit, end: now, label: `последние ${a}` };
  }

  const parts = a.replace(/[—–]/g, ' ').split(/\s+/).filter(Boolean);
  if (parts.length < 1 || parts.length > 2) throw new UserError(HELP_PERIOD);
  const dates = parts.map(parseDate).sort((p, q) => Date.UTC(p.y, p.m - 1, p.d) - Date.UTC(q.y, q.m - 1, q.d));
  const first = dates[0];
  const last = dates[dates.length - 1];
  const start = midnight(first.y, first.m, first.d);
  const end = midnight(last.y, last.m, last.d + 1);
  const label = parts.length === 1 ? fmtDate(start) : `${fmtDate(start)} – ${fmtDate(end - 1)}`;
  return { start, end, label };
}
