import time
from dataclasses import dataclass
from datetime import datetime, timedelta
from zoneinfo import ZoneInfo

WEEKDAYS = [
    "понедельник", "вторник", "среда", "четверг", "пятница", "суббота", "воскресенье",
]


@dataclass
class Ctx:
    cfg: object
    db: object
    collector: object
    llm: object

    @property
    def tz(self) -> ZoneInfo:
        return self.cfg.tz


def split_filter(args: str | None) -> tuple[str | None, str]:
    """'@anti 7d' -> ('anti', '7d'). Токен с @ — фильтр по каналу."""
    filt, rest = None, []
    for tok in (args or "").split():
        if tok.startswith("@") and len(tok) > 1 and filt is None:
            filt = tok[1:].lower()
        else:
            rest.append(tok)
    return filt, " ".join(rest)


def pick_channels(channels: list[dict], filt: str | None) -> list[dict]:
    if not filt:
        return channels
    return [
        c
        for c in channels
        if filt in (c["title"] or "").lower() or filt in (c["username"] or "").lower()
    ]


def first_line(text: str, n: int = 70) -> str:
    line = text.strip().split("\n", 1)[0]
    return line if len(line) <= n else line[: n - 1] + "…"


def fmt_post(p: dict, tz: ZoneInfo, limit: int = 700) -> str:
    dt = datetime.fromtimestamp(p["date"], tz).strftime("%d.%m %H:%M")
    text = p["text"].strip()
    if len(text) > limit:
        text = text[:limit] + "…"
    return (
        f"[{dt}] 👁{p['views']} ❤{p['reactions']} 💬{p['replies']} ↗{p['forwards']}\n"
        f"{text}\n{p['link']}"
    )


def chunk_posts(posts: list[dict], tz: ZoneInfo, budget: int = 50000) -> list[str]:
    chunks, cur, size = [], [], 0
    for p in posts:
        s = fmt_post(p, tz)
        if cur and size + len(s) > budget:
            chunks.append("\n\n".join(cur))
            cur, size = [], 0
        cur.append(s)
        size += len(s) + 2
    if cur:
        chunks.append("\n\n".join(cur))
    return chunks


def stats_block(posts: list[dict]) -> str:
    n = len(posts)
    views = sum(p["views"] for p in posts)
    reacts = sum(p["reactions"] for p in posts)
    top = sorted(posts, key=lambda p: p["views"], reverse=True)[:3]
    lines = [
        f"📊 Постов: {n} · просмотров: {views} (в среднем {views // n}) · реакций: {reacts}",
        "🏆 Топ по просмотрам:",
    ]
    for p in top:
        lines.append(f"  {p['views']} — {first_line(p['text'])}\n  {p['link']}")
    return "\n".join(lines)


async def build_summary(
    ctx: Ctx, start: datetime, end: datetime, label: str, filt: str | None = None
) -> str:
    chans = pick_channels(await ctx.db.channels(), filt)
    if not chans:
        return "Каналы не найдены. Список: /channels"
    parts = []
    for ch in chans:
        title = ch["title"]
        posts = await ctx.db.get_posts(
            int(start.timestamp()), int(end.timestamp()), [ch["id"]]
        )
        if not posts:
            parts.append(f"━━ {title} · {label} ━━\nПостов с текстом за период нет.")
            continue
        body = await ctx.llm.summarize(chunk_posts(posts, ctx.tz), label, title)
        parts.append(f"━━ {title} · {label} ━━\n{stats_block(posts)}\n\n{body}")
    return "\n\n".join(parts)


async def build_ideas(ctx: Ctx, filt: str | None = None, focus: str | None = None) -> str:
    chans = pick_channels(await ctx.db.channels(), filt)
    if not chans:
        return "Каналы не найдены. Список: /channels"
    now = datetime.now(ctx.tz)
    tomorrow = now + timedelta(days=1)
    today = f"{now:%d.%m.%Y}, {WEEKDAYS[now.weekday()]} (пост пойдёт {tomorrow:%d.%m}, {WEEKDAYS[tomorrow.weekday()]})"
    ts = int(time.time())
    parts = []
    for ch in chans:
        recent = await ctx.db.get_posts(ts - 14 * 86400, ts + 60, [ch["id"]])
        if not recent:
            parts.append(f"━━ {ch['title']} ━━\nНет свежих постов для анализа. Попробуй /sync")
            continue
        old = await ctx.db.get_posts(ts - 90 * 86400, ts + 60, [ch["id"]])
        top = sorted(old, key=lambda p: p["views"], reverse=True)[:15]
        recent_txt = "\n\n".join(fmt_post(p, ctx.tz, 500) for p in recent[-40:])
        top_txt = "\n\n".join(fmt_post(p, ctx.tz, 500) for p in top)
        body = await ctx.llm.ideas(ch["title"], today, recent_txt, top_txt, focus)
        parts.append(f"━━ 💡 Идеи на завтра · {ch['title']} ━━\n{body}")
    return "\n\n".join(parts)


async def build_post(ctx: Ctx, filt: str | None, topic: str) -> str:
    chans = pick_channels(await ctx.db.channels(), filt)
    if len(chans) != 1:
        return "Укажи один канал: /post @канал тема и факты. Список: /channels"
    ch = chans[0]
    ts = int(time.time())
    posts = await ctx.db.get_posts(ts - 90 * 86400, ts + 60, [ch["id"]])
    posts = [p for p in posts if len(p["text"].strip()) >= 200]
    if not posts:
        return "Мало постов для образца. Сначала /sync"
    top = sorted(posts, key=lambda p: p["views"], reverse=True)[:8]
    samples = "\n\n---\n\n".join(p["text"].strip()[:1500] for p in top)
    return await ctx.llm.post(ch["title"], topic, samples)
