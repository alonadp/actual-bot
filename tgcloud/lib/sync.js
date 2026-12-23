import { REFRESH_DAYS } from './config.js';
import { listChannels, syncChannel } from './store.js';

export async function syncAll(now = Math.floor(Date.now() / 1000)) {
  let added = 0;
  const failed = [];
  for (const ch of await listChannels()) {
    try {
      added += await syncChannel(ch.username, now - REFRESH_DAYS * 86400);
    } catch (e) {
      console.error(e);
      failed.push(`@${ch.username}: ${e.message}`);
    }
  }
  return { added, failed };
}
