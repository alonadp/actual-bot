import { table, integer, text, index, primaryKey } from 'sdk/db';

export const channels = table('channels', {
  username: text('username').primaryKey(),
  title: text('title').notNull(),
});

export const posts = table(
  'posts',
  {
    channel: text('channel').notNull(),
    msgId: integer('msg_id').notNull(),
    date: integer('date').notNull(),
    text: text('text').notNull().default(''),
    views: integer('views').notNull().default(0),
    reactions: integer('reactions').notNull().default(0),
    media: text('media'),
  },
  (t) => ({
    pk: primaryKey({ columns: [t.channel, t.msgId] }),
    byDate: index('idx_posts_channel_date').on(t.channel, t.date),
  }),
);
