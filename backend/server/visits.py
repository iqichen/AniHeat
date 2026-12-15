"""今日访问次数（PV：网页每加载一次算一次）和续作导出图次数。

- 网页每次加载（刷新、新开标签页）报一次 visit；同一页面里切 Tab、切季度不报。
- 日期按北京时间（Asia/Shanghai）零点切。
- 存在 data/web.db 的 daily 表：kind=visit（key 空）、kind=curve_export（key=bgm_id），历史天数全留。
- /api/visits 只返回今日访问数；导出图次数只记录，不对外返回。
"""
from __future__ import annotations

import threading
from typing import Callable

from backend.lib import db

from backend.lib import timeutil


def beijing_today() -> str:
    return timeutil.today_str()


class VisitStore:
    def __init__(self, today: Callable[[], str] = beijing_today) -> None:
        self._today = today
        self.mu = threading.Lock()

    def _visits(self, con, day: str) -> int:
        row = con.execute("SELECT sum(n) FROM daily WHERE day=? AND kind='visit'", (day,)).fetchone()
        return int(row[0] or 0) if row else 0

    def record_visit(self) -> int:
        """记一次访问（页面加载一次），返回今日的总次数。"""
        day = self._today()
        with self.mu:
            con = db.web()
            try:
                db.bump_daily(con, day, "visit")
                return self._visits(con, day)
            finally:
                con.close()

    def record_export(self, anime_id: int) -> None:
        with self.mu:
            con = db.web()
            try:
                db.bump_daily(con, self._today(), "curve_export", str(anime_id))
            finally:
                con.close()

    def today_payload(self) -> dict:
        day = self._today()
        con = db.web()
        try:
            v = self._visits(con, day)
        finally:
            con.close()
        return {"visits": v}


visits = VisitStore()
