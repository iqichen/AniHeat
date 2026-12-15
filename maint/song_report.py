"""背景音乐偏好：每首歌的平均播放进度、听歌次数、切歌次数（读 web.db 的 song 表，只读）。

用法：python -m maint.song_report            # 按平均进度从高到低
      python -m maint.song_report --by plays # 按听歌次数 / --by skips 按切歌次数
"""
from __future__ import annotations

import argparse
import os
import sqlite3
import unicodedata

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
WEB_DB = os.environ.get("FJ_WEB_DB") or os.path.join(ROOT, "data", "web.db")
ORDER = {"progress": "avg DESC, plays DESC", "plays": "plays DESC, avg DESC", "skips": "skips DESC, plays DESC"}


def _pad(text: str, width: int) -> str:
    w = sum(2 if unicodedata.east_asian_width(c) in "WF" else 1 for c in text)
    return text + " " * max(0, width - w)


def main() -> None:
    ap = argparse.ArgumentParser()
    ap.add_argument("--by", choices=ORDER, default="progress")
    a = ap.parse_args()
    con = sqlite3.connect(f"file:{WEB_DB}?mode=ro", uri=True)
    try:
        rows = con.execute(f"SELECT title, progress_sum * 1.0 / plays AS avg, plays, skips FROM song "
                           f"WHERE plays > 0 ORDER BY {ORDER[a.by]}").fetchall()
    except sqlite3.OperationalError:
        rows = []
    if not rows:
        print("还没有听歌记录")
        return
    print(f"{_pad('歌名', 44)}{'平均进度':>8}{'听歌':>6}{'切歌':>6}")
    for title, avg, plays, skips in rows:
        print(f"{_pad(title, 44)}{avg * 100:>9.1f}%{plays:>7}{skips:>7}")


if __name__ == "__main__":
    main()
