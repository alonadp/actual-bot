import re
from datetime import datetime, timedelta
from zoneinfo import ZoneInfo

HELP = (
    "Не понял период. Примеры: today, вчера, 7d, 2w, 1m, 12h, "
    "2026-12-01 2026-12-14, 01.12.2026"
)

_DATE_FORMATS = ("%Y-%m-%d", "%d.%m.%Y", "%d.%m.%y")


def _parse_date(s: str, tz: ZoneInfo) -> datetime:
    for fmt in _DATE_FORMATS:
        try:
            return datetime.strptime(s, fmt).replace(tzinfo=tz)
        except ValueError:
            continue
    raise ValueError(HELP)


def parse_period(arg: str | None, tz: ZoneInfo, now: datetime | None = None):
    """Возвращает (start, end, label). end не включается."""
    now = now or datetime.now(tz)
    a = (arg or "").strip().lower()
    sod = now.replace(hour=0, minute=0, second=0, microsecond=0)

    if a in ("", "week", "неделя"):
        a = "7d"
    if a in ("today", "сегодня"):
        return sod, now, "сегодня"
    if a in ("yesterday", "вчера"):
        return sod - timedelta(days=1), sod, "вчера"

    m = re.fullmatch(r"(\d+)\s*([a-zа-я]+)", a)
    if m:
        n, u = int(m.group(1)), m.group(2)[0]
        if u in "hч":
            delta = timedelta(hours=n)
        elif u in "dд":
            delta = timedelta(days=n)
        elif u in "wн":
            delta = timedelta(days=7 * n)
        elif u in "mм":
            delta = timedelta(days=30 * n)
        else:
            raise ValueError(HELP)
        return now - delta, now, f"последние {a}"

    parts = a.replace("—", " ").replace("–", " ").split()
    if len(parts) == 1:
        d = _parse_date(parts[0], tz)
        return d, d + timedelta(days=1), d.strftime("%d.%m.%Y")
    if len(parts) == 2:
        d1, d2 = _parse_date(parts[0], tz), _parse_date(parts[1], tz)
        if d1 > d2:
            d1, d2 = d2, d1
        return d1, d2 + timedelta(days=1), f"{d1:%d.%m.%Y} – {d2:%d.%m.%Y}"
    raise ValueError(HELP)
