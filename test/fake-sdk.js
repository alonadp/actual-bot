// Заглушка платформы для тестов: настоящий SQLite, всё остальное в памяти.
import { DatabaseSync } from 'node:sqlite';

const sqlite = new DatabaseSync(':memory:');
sqlite.exec(`
  CREATE TABLE channels(username TEXT PRIMARY KEY, title TEXT NOT NULL);
  CREATE TABLE posts(channel TEXT NOT NULL, msg_id INTEGER NOT NULL, date INTEGER NOT NULL,
    text TEXT NOT NULL DEFAULT '', views INTEGER NOT NULL DEFAULT 0,
    reactions INTEGER NOT NULL DEFAULT 0, media TEXT, PRIMARY KEY(channel, msg_id));
`);
const run = (method) => async (sql, params = {}) => sqlite.prepare(sql)[method](params);
export const db = {
  all: run('all'),
  get: run('get'),
  run: async (sql, params = {}) => ({ rowsAffected: Number(sqlite.prepare(sql).run(params).changes) }),
};

export const state = { sent: [], queued: [], kv: new Map(), fetch: null };
export const api = {
  sendMessage: async (p) => void state.sent.push(p),
  answerCallbackQuery: async () => {},
  setMyCommands: async () => {},
};
export const kv = {
  get: async (k) => state.kv.get(k) ?? null,
  set: async (k, v) => void state.kv.set(k, v),
  add: async (k, v) => (state.kv.has(k) ? false : !!state.kv.set(k, v)),
};
export const tasks = {
  enqueue: async (name, input, opts) => void state.queued.push({ name, input: structuredClone(input), opts }),
};
export const fetch = (...args) => state.fetch(...args);

// Для schema.js, если его импортируют.
export const table = () => ({});
export const integer = table, text = table, index = table, primaryKey = table;
