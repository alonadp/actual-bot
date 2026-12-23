import { buildIdeas } from '../lib/digest.js';
import { perChannel } from '../lib/queue.js';

export default async function (input, ctx) {
  await perChannel(input, ctx, (ch) => buildIdeas(ch, input.focus));
}
