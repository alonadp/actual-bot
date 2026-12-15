import asyncio
import os
import sys
import tempfile
import time
from datetime import datetime
from zoneinfo import ZoneInfo

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))

from app.db import DB  # noqa: E402
from app.periods import parse_period  # noqa: E402
from app.service import chunk_posts, split_filter, stats_block  # noqa: E402

TZ = ZoneInfo("Europe/Kyiv")
NOW = datetime(2026, 12, 15, 23, 0, tzinfo=TZ)


def test_periods():
    s, e, _ = parse_period("7d", TZ, NOW)
    assert (e - s).days == 7
    s, e, _ = parse_period("вчера", TZ, NOW)
    assert s.day == 14 and e.day == 15 and e.hour == 0
    s, e, _ = parse_period("2026-12-01 2026-12-03", TZ, NOW)
    assert (e - s).days == 3
    s, e, _ = parse_period("01.12.2026", TZ, NOW)
    assert (e - s).days == 1
    s, e, _ = parse_period("2н", TZ, NOW)
    assert (e - s).days == 14
    s, e, _ = parse_period("1m", TZ, NOW)
    assert (e - s).days == 30
    s, e, _ = parse_period("", TZ, NOW)
    assert (e - s).days == 7
    try:
        parse_period("абракадабра", TZ, NOW)
    except ValueError:
        pass
    else:
        raise AssertionError("должно упасть")


def test_filter():
    assert split_filter("@anti 7d") == ("anti", "7d")
    assert split_filter("7d") == (None, "7d")
    assert split_filter(None) == (None, "")


def test_db_and_chunks():
    async def run():
        with tempfile.TemporaryDirectory() as d:
            db = await DB.open(os.path.join(d, "t.db"))
            await db.upsert_channel(1, "ch", "Канал")
            now = int(time.time())
            for i in range(1, 6):
                await db.upsert_post(
                    dict(channel_id=1, msg_id=i, date=now - i * 3600, text=f"пост {i}",
                         views=i * 100, forwards=0, reactions=i, replies=0, media=None,
                         link=f"https://t.me/ch/{i}")
                )
            await db.upsert_post(
                dict(channel_id=1, msg_id=9, date=now, text="", views=1, forwards=0,
                     reactions=0, replies=0, media="photo", link="x")
            )
            await db.commit()
            assert await db.max_msg_id(1) == 9
            posts = await db.get_posts(now - 86400, now + 60)
            assert len(posts) == 5  # пустой текст отфильтрован
            # апдейт статистики
            await db.upsert_post(dict(posts[0] | {"views": 999}))
            posts = await db.get_posts(now - 86400, now + 60, [1])
            assert max(p["views"] for p in posts) == 999
            assert len(chunk_posts(posts, TZ, budget=60)) > 1
            assert "Постов: 5" in stats_block(posts)
            chans = await db.channels()
            assert chans[0]["n"] == 6
            await db.close()

    asyncio.run(run())


if __name__ == "__main__":
    test_periods()
    test_filter()
    test_db_and_chunks()
    print("ok")
