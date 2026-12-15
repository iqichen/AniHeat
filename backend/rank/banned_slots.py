"""搜索词屏蔽的番在番剧榜上的位置（tuning.json ban_blocked）。

勾上的照常算热度。精排进了可见的 15 格（DASHBOARD_RANK_COUNT）就留在原位；
没进精排、或排不进可见格的，接到番剧榜末尾，按 Bangumi 评分人数从高到低。没勾上的不补。
在原位和在榜尾都带屏蔽徽章（poster 按番名查 ban_status，文案见 config.BAN_LABEL_BLOCKED）。
放到榜尾后可见格变少，原位的搜索词屏蔽番可能被挤出，所以反复算到稳定。被挤出 15 格的番接在后面（数据留着，图上不显示）。
JSON 里 banned_slots 记放到榜尾的 bgm_id。
网站每轮出榜 heat_cache.save_deep_heat 会套用；已有 JSON 手动补套用：python -m maint.apply_banned_slots <季度…|all> [--apply]。
"""
from __future__ import annotations

import os
import sqlite3

from backend.lib import config, manual_lists

ROOT = os.path.dirname(os.path.dirname(os.path.dirname(os.path.abspath(__file__))))


def blocked_ids() -> set[int]:
    """tuning.json ban_blocked（搜索词屏蔽）里的番。"""
    return {bid for bid, status in manual_lists.tuning().ban_anime.items() if status == "hard"}


def _votes(ids: set[int]) -> dict[int, int]:
    if not ids:
        return {}
    con = sqlite3.connect(os.path.join(ROOT, "data", "anime.db"))
    try:
        q = ",".join("?" * len(ids))
        rows = con.execute(
            f"SELECT bgm_id, COALESCE(bgm_votes, 0) FROM anime WHERE bgm_id IN ({q})", tuple(ids)).fetchall()
    finally:
        con.close()
    return {int(b): int(v) for b, v in rows}


def _bid(r) -> int | None:
    return int(r[2]) if len(r) > 2 and r[2] is not None else None


def ensure_checked_blocked(run) -> None:
    """这一轮勾上的搜索词屏蔽番，没进精排结果的补一行热度 0。出榜时 apply 把它们排到榜尾。"""
    blocked = blocked_ids()
    present: set[int] = set()
    for _name, info in run.board.animes:
        bid = (info or {}).get("bgm_id")
        if bid:
            present.add(int(bid))
    from backend.lib import common
    for row in run.rows:
        title = common.row_title(row)
        if title not in run.included:
            continue
        bid = row.get("bangumi_id")
        if not bid or int(bid) not in blocked or int(bid) in present:
            continue
        run.board.animes.append((title, {"score": 0, "bgm_id": int(bid)}))
        present.add(int(bid))


def apply(record: dict) -> dict:
    """按上面的规则排番剧榜（record 是 deep_heat 格式，原地改并返回）。位置只看这一轮结果。"""
    rows = [list(r) for r in (record.get("animes") or [])]
    record.pop("banned_slots", None)
    rows.sort(key=lambda r: -int(r[1] or 0))
    blocked = blocked_ids()
    force = {int(b) for b in (record.pop("force_tail", None) or [])}
    present = {_bid(r) for r in rows if _bid(r) in blocked or _bid(r) in force}
    if not present:
        record["animes"] = rows
        return record
    votes = _votes(present)
    cands = sorted(present, key=lambda b: (-votes.get(b, 0), b))
    by_id = {_bid(r): r for r in rows if _bid(r) is not None}
    slots = config.DASHBOARD_RANK_COUNT
    tail: list[int] = []
    while True:
        tail_set = set(tail)
        body = [r for r in rows if _bid(r) not in tail_set]
        keep = slots - len(tail)
        visible = {_bid(r) for r in body[:max(keep, 0)] if _bid(r) not in force}
        new_tail = [b for b in cands if b in force or b not in visible][:slots]
        if set(new_tail) == tail_set:
            break
        tail = new_tail
    tail_rows = [by_id[b] for b in cands if b in set(tail)]
    tail_set = { _bid(r) for r in tail_rows }
    body = [r for r in rows if _bid(r) not in tail_set]
    keep = slots - len(tail_rows)
    record["animes"] = body[:max(keep, 0)] + tail_rows + body[max(keep, 0):]
    if tail_rows:
        record["banned_slots"] = [r[2] for r in tail_rows]
    return record
