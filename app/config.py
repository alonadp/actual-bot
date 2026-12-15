import os
from dataclasses import dataclass
from zoneinfo import ZoneInfo

from dotenv import load_dotenv

load_dotenv()


def _list(name: str) -> list[str]:
    return [x.strip() for x in os.getenv(name, "").split(",") if x.strip()]


def _req(name: str) -> str:
    v = os.getenv(name, "").strip()
    if not v:
        raise RuntimeError(f"В .env не заполнено: {name}")
    return v


@dataclass(frozen=True)
class Settings:
    bot_token: str
    admin_ids: list[int]
    api_id: int
    api_hash: str
    tg_session: str
    session_file: str
    channels: list[str]
    anthropic_key: str
    model: str
    db_path: str
    tz: ZoneInfo
    daily_hour: int
    sync_minutes: int


def load() -> Settings:
    channels = _list("CHANNELS")
    if not channels:
        raise RuntimeError("В .env не заполнено: CHANNELS")
    admins = [int(x) for x in _list("ADMIN_IDS")]
    if not admins:
        raise RuntimeError("В .env не заполнено: ADMIN_IDS (бот должен быть только для тебя)")
    db_path = os.getenv("DB_PATH", "data/actual.db").strip()
    return Settings(
        bot_token=_req("BOT_TOKEN"),
        admin_ids=admins,
        api_id=int(_req("API_ID")),
        api_hash=_req("API_HASH"),
        tg_session=os.getenv("TG_SESSION", "").strip(),
        session_file=os.path.join(os.path.dirname(db_path) or ".", "session.txt"),
        channels=channels,
        anthropic_key=_req("ANTHROPIC_API_KEY"),
        model=os.getenv("MODEL", "claude-sonnet-5-5").strip(),
        db_path=db_path,
        tz=ZoneInfo(os.getenv("TZ", "Europe/Kyiv").strip()),
        daily_hour=int(os.getenv("DAILY_HOUR", "9")),
        sync_minutes=int(os.getenv("SYNC_MINUTES", "30")),
    )
