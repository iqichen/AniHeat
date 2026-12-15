"""全项目统一时间：一律北京时间（UTC+8，无夏令时）。不要在别处直接用 datetime.now()/date.today()/pytz。"""
from __future__ import annotations

import datetime as _dt
import time as _time

TZ = _dt.timezone(_dt.timedelta(hours=8), "Asia/Shanghai")


def now() -> _dt.datetime:
    """当前北京时间（带时区）。"""
    return _dt.datetime.now(TZ)


def today() -> _dt.date:
    """北京时间的今日。"""
    return now().date()


def today_str() -> str:
    return today().isoformat()


def ts() -> float:
    """Unix 时间戳（与时区无关）。"""
    return _time.time()


def from_ts(t: float) -> _dt.datetime:
    """时间戳 → 北京时间。"""
    return _dt.datetime.fromtimestamp(t, TZ)


def to_bj(d: _dt.datetime) -> _dt.datetime:
    """任意 datetime → 北京时间；不带时区的视为北京时间。"""
    return d.replace(tzinfo=TZ) if d.tzinfo is None else d.astimezone(TZ)


def day_start(day: _dt.date) -> _dt.datetime:
    """北京时间某天 00:00:00。"""
    return _dt.datetime(day.year, day.month, day.day, tzinfo=TZ)


def day_end(day: _dt.date) -> _dt.datetime:
    """北京时间某天 23:59:59。"""
    return _dt.datetime(day.year, day.month, day.day, 23, 59, 59, tzinfo=TZ)


def iso(d: _dt.datetime | None = None) -> str:
    """北京时间 ISO 串（秒），如 2026-10-15T01:12:00+08:00。"""
    return to_bj(d or now()).isoformat(timespec="seconds")


def stamp() -> str:
    """文件名用：YYYYmmdd_HHMMSS（北京时间）。"""
    return now().strftime("%Y%m%d_%H%M%S")


def parse(s: str) -> _dt.datetime | None:
    """库里/JSON 里的时间串 → 北京时间 datetime；空或解析不了返回 None。不带时区的视为北京时间。"""
    text = (s or "").strip()
    if not text:
        return None
    try:
        return to_bj(_dt.datetime.fromisoformat(text))
    except ValueError:
        return None
