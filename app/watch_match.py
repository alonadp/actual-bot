"""Сверка «кто уже писал»: отпечаток поста и поиск по отпечаткам.

Чистые функции без Telegram и базы: их же сможет вызывать будущий парсер находок.
Из отпечатка исходный текст не восстановить: слова хранятся хэшами по 4 байта.
"""

import hashlib
import math
import re
from array import array
from collections import Counter
from dataclasses import dataclass, field
from urllib.parse import parse_qsl, urlencode, urlsplit

URL_RE = re.compile(r"(?:https?://|(?:t|telegram)\.me/)[^\s<>()\[\]\"'«»]+", re.I)
_BARE_RE = re.compile(r"(?<![\w@./-])(?:www\.)?(?:[a-z0-9-]+\.)+[a-z]{2,}(?:/\S*)?", re.I)
_BOT_RE = re.compile(r"(?<![\w/])@(\w*bot)\b", re.I)
_WORD_RE = re.compile(r"[a-z][a-z0-9]+|[а-яіїєґ]{3,}|\d{3,}")
_TRACK = {"ref", "referral", "refcode", "fbclid", "gclid", "yclid", "igshid", "start", "startapp"}
# Общие площадки: совпадение одного домена ещё ничего не значит.
_SHARED = {
    "t.me", "x.com", "github.com", "youtube.com", "youtu.be", "medium.com", "docs.google.com",
    "forms.gle", "linktr.ee", "telegra.ph", "discord.gg", "discord.com", "google.com",
    "reddit.com", "instagram.com", "tiktok.com", "apps.apple.com", "play.google.com",
}
_STOP = set(
    "без более был была были было быть вам вас весь вот все всё всех где даже два для его если есть "
    "ещё еще же зато или как какой когда который которые кто лишь между меня мне можно мой нас нам "
    "наш них нет ней нужно оно она они очень под после потом почему при про раз сам свой себя сейчас "
    "так также там тем теперь тоже только тут тебя тебе уже хотя через чем что чтобы эта эти это "
    "этот этого этом канал канале подписаться подписывайтесь ссылка ссылке читать "
    "the and for you your with from this that are was will has have can not http https www com".split()
)
_ENDINGS = sorted(
    "иями ями ами ией иям ием иях ого его ому ему ыми ими ов ев ей ам ям ах ях ом ем ую юю ая яя ое ее "
    "ые ие ый ий ой ых их ым им ешь ет ут ют ат ят ит ишь ете ите ла ло ли ть ти ть ся сь а я о е и ы у ю ь й і ї є".split(),
    key=len, reverse=True,
)

_GENERIC = {"blog", "docs", "app", "help", "support", "news", "co", "www", "dev", "ai"}

SHORT = 6  # запрос до стольких слов считаем темой, длиннее — текстом поста


def url_key(url: str) -> str:
    """Ссылка без www, меток и реферальных хвостов: одинаковые ссылки дают один ключ."""
    url = url.strip().rstrip(".,;:!?…*_")
    if "://" not in url:
        url = "https://" + url
    try:
        p = urlsplit(url)
        host = (p.hostname or "").removeprefix("www.").removeprefix("mobile.")
    except ValueError:
        return ""
    host = {"telegram.me": "t.me", "twitter.com": "x.com"}.get(host, host)
    path = p.path.rstrip("/")
    if host == "t.me":
        path = path.removeprefix("/s").lower() if path.startswith("/s/") else path.lower()
    query = urlencode(sorted(
        (k, v) for k, v in parse_qsl(p.query)
        if not k.lower().startswith("utm_") and k.lower() not in _TRACK
    ))
    return host + path + ("?" + query if query else "")


def _links(text: str, urls=()) -> set[str]:
    out = set()
    plain = URL_RE.sub(" ", text)
    for u in [*URL_RE.findall(text), *urls, *_BARE_RE.findall(plain),
              *("t.me/" + b for b in _BOT_RE.findall(plain))]:
        if u and not u.lower().startswith(("tg:", "mailto:")):
            key = url_key(u)
            # t.me/канал без номера поста — подпись или упоминание, а вот бот сам бывает темой
            if key and (key.endswith("bot") or not re.fullmatch(r"t\.me(/[^/?]+)?", key)):
                out.add(key)
    return out


def _host(key: str) -> str:
    return key.split("/")[0].split("?")[0]


def _stem(w: str) -> str:
    if w[0].isdigit():
        return w
    if w[0].isascii():
        return w[:-1] if len(w) > 4 and w.endswith("s") and not w.endswith("ss") else w
    for suf in _ENDINGS:
        if w.endswith(suf) and len(w) - len(suf) >= 4:
            w = w[: -len(suf)]
            break
    return w[:7].rstrip("ь")


def _hash(stem: str) -> int:
    h = int.from_bytes(hashlib.blake2b(stem.encode(), digest_size=4).digest(), "big")
    # младший бит = латиница: названия проектов весят больше обычных слов
    return h | 1 if stem[0].isascii() and stem[0].isalpha() else h & ~1


def _words(text: str) -> dict[int, str]:
    """хэш основы -> слово, как оно стояло в тексте."""
    text = URL_RE.sub(" ", text).lower().replace("ё", "е")
    out: dict[int, str] = {}
    for w in _WORD_RE.findall(text):
        if w not in _STOP:
            out.setdefault(_hash(_stem(w)), w)
    return out


def fingerprint(text: str, urls=()) -> tuple[bytes, str]:
    """(слова поста хэшами, ссылки через перевод строки) — это всё, что хранится о содержании."""
    text = text or ""
    terms = array("I", sorted(_words(text)))
    return terms.tobytes(), "\n".join(sorted(_links(text, urls)))


@dataclass
class Query:
    raw: str
    words: dict[int, str]
    links: set[str]

    @classmethod
    def parse(cls, text: str, urls=()) -> "Query":
        text = (text or "").strip()[:8000]
        links = _links(text, urls)
        words = _words(_BARE_RE.sub(" ", text))
        if links and not words:
            # прислали одну ссылку: ищем и её, и название из домена (у канала может быть реферальная)
            names = [_host(u).split(".")[-2] for u in links if _host(u) not in _SHARED and "." in _host(u)]
            words = _words(" ".join(n for n in names if n not in _GENERIC))
        return cls(text, words, links)

    @property
    def empty(self) -> bool:
        return not self.words and not self.links


@dataclass
class Match:
    channel_id: int
    msg_id: int
    date: int
    kind: str  # link | text | topic | site
    score: float
    extra: dict = field(default_factory=dict)


# чем меньше, тем надёжнее совпадение
RANK = {"link": 0, "text": 1, "topic": 2, "site": 3}


def _footer_links(rows: list[dict]) -> dict[int, set[str]]:
    """Ссылки, которые канал ставит почти в каждый пост (реклама, чат), темой не считаем."""
    total, seen = Counter(), {}
    for r in rows:
        total[r["channel_id"]] += 1
        if r["links"]:
            seen.setdefault(r["channel_id"], Counter()).update(r["links"].split("\n"))
    return {
        cid: {u for u, n in c.items() if n >= 5 and n > 0.15 * total[cid]}
        for cid, c in seen.items()
    }


def find(rows: list[dict], q: Query) -> list[Match]:
    """rows: channel_id, msg_id, date, terms, links. Сначала надёжные совпадения, внутри — ранние."""
    if q.empty or not rows:
        return []
    footers = _footer_links(rows)
    sites = {_host(u) for u in q.links} - _SHARED
    posts, df = [], Counter()
    for r in rows:
        terms = array("I")
        terms.frombytes(r["terms"])
        posts.append((r, terms))
        if q.words:
            df.update(terms)
    n = len(rows)

    def weight(t: int) -> float:
        w = math.log((n + 1) / (df[t] + 0.5)) * (1.6 if t & 1 else 1.0)
        # обычное слово, которого нет ни в одном посте, не должно перевешивать название проекта
        return w if df[t] or t & 1 else w / 2

    wq = {t: max(weight(t), 0.05) for t in q.words}
    norm_q = sum(wq.values())
    short = len(wq) <= SHORT
    found = []
    for r, terms in posts:
        links = set(r["links"].split("\n")) - footers.get(r["channel_id"], set()) if r["links"] else set()
        kind, score = None, 0.0
        if q.links & links:
            kind, score = "link", 1.0
        elif wq:
            common = [t for t in terms if t in wq]
            got = sum(wq[t] for t in common)
            if short:
                score = got / norm_q
                kind = "topic" if score >= 0.6 else None
            elif len(common) >= 3:
                norm_p = sum(max(weight(t), 0.05) for t in terms)
                score = got / math.sqrt(norm_q * norm_p)
                kind = "text" if score >= 0.6 else "topic" if score >= 0.2 else None
        if kind is None and sites & {_host(u) for u in links}:
            kind, score = "site", 0.5
        if kind:
            found.append(Match(r["channel_id"], r["msg_id"], r["date"], kind, round(score, 2)))
    found.sort(key=lambda m: (RANK[m.kind], m.date))
    return found


def search_words(rows: list[dict], q: Query, limit: int = 2) -> str:
    """Самые редкие слова запроса — для поиска по истории на стороне Telegram."""
    if not q.words:
        return sorted(q.links)[0].split("?")[0].removeprefix("t.me/")
    if len(q.words) <= 3:
        return " ".join(q.words.values())
    df = Counter()
    for r in rows:
        terms = array("I")
        terms.frombytes(r["terms"])
        df.update(t for t in terms if t in q.words)
    best = sorted(q.words, key=lambda t: (df[t], not t & 1, -len(q.words[t])))
    return " ".join(q.words[t] for t in best[:limit])


def covers(q: Query, terms: bytes, links: str) -> bool:
    """Подходит ли пост, найденный поиском Telegram, под запрос."""
    if q.links & set(links.split("\n")):
        return True
    if not q.words:
        return False
    have = array("I")
    have.frombytes(terms)
    common = len(set(have) & set(q.words))
    return common >= (math.ceil(0.6 * len(q.words)) if len(q.words) <= SHORT else 3)
