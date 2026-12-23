import { buildSummary } from '../lib/digest.js';
import { perChannel } from '../lib/queue.js';

export default async function (input, ctx) {
  await perChannel(input, ctx, (ch) => buildSummary(ch, input.start, input.end, input.label));
}
