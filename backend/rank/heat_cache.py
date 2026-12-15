"""精排榜单：这一季算好的分数存成 cache/heat/deep_heat_{年}_{月}.json，读回来出图。"""
from __future__ import annotations

import json
import os
import re
import threading
from typing import TYPE_CHECKING, Protocol

from backend.lib import timeutil
from backend.lib.db import ensure_parent

if TYPE_CHECKING:
    from backend.rank.season import SeasonContext


class RankBoard(Protocol):
    animes: list
    males: list
    females: list


def _write_json(path: str, data: dict) -> None:
    """先写本线程自己的临时文件再换名：读榜单补写和排行出榜同时写同一季时不会互相截断。"""
    ensure_parent(path)
    tmp = f"{path}.{os.getpid()}.{threading.get_ident()}.tmp"
    with open(tmp, "w", encoding="utf-8") as fh:
        json.dump(data, fh, ensure_ascii=False)
    os.replace(tmp, path)


def _board_record(board: RankBoard, now: int) -> dict:
    when = timeutil.from_ts(int(now))
    force_tail: list[int] = []

    def anime_rows(rows: list) -> list:
        built = []
        for name, info in rows:
            info = info or {}
            row = [name, int(info.get("score") or 0)]
            if info.get("bgm_id"):
                row.append(int(info["bgm_id"]))
            if info.get("force_tail") and info.get("bgm_id"):
                force_tail.append(int(info["bgm_id"]))
            built.append(row)
        return built

    def char_rows(rows: list) -> list:
        return [[name, int((info or {}).get("score") or 0), str((info or {}).get("anime") or "")] for name, info in rows]

    record = {
        "time": when.isoformat(timespec="seconds"),
        "animes": anime_rows(board.animes),
        "males": char_rows(board.males),
        "females": char_rows(board.females),
    }
    if force_tail:
        record["force_tail"] = force_tail
    return record


_JOB_RE = re.compile(r"^[A-Za-z0-9_-]{1,64}$")

def board_counts(record: dict | None) -> dict[str, int]:
    """榜单上实际显示的条数：番剧 / 男 / 女各取前 DASHBOARD_RANK_COUNT（和 boards、poster 一样），不是候选或勾选数。"""
    from backend.lib import config
    n = config.DASHBOARD_RANK_COUNT
    return {k: min(len((record or {}).get(k) or []), n) for k in ("animes", "males", "females")}


def is_full(record: dict | None) -> bool:
    """三栏（番剧 / 男 / 女）都显示满 DASHBOARD_RANK_COUNT 条。"""
    from backend.lib import config
    return all(v >= config.DASHBOARD_RANK_COUNT for v in board_counts(record).values())


def partial_path(season: "SeasonContext", job_id: str) -> str:
    """没满、没覆盖公共榜单的那一轮另存的位置：cache/heat/partial/deep_heat_{年}_{月}.{jobId}.json。jobId 不合法返回空串。"""
    if not job_id or not _JOB_RE.match(job_id):
        return ""
    base = os.path.basename(season.deep_heat_path).replace(".json", f".{job_id}.json")
    return os.path.join(os.path.dirname(season.deep_heat_path), "partial", base)


def partial_deep_heat(season: "SeasonContext", job_id: str) -> dict | None:
    """按 jobId 读这一轮另存的（没填满、没进公共榜单的）结果。没有就 None。"""
    path = partial_path(season, job_id)
    if not path or not os.path.exists(path):
        return None
    try:
        with open(path, encoding="utf-8") as fh:
            data = json.load(fh)
    except (OSError, json.JSONDecodeError):
        return None
    return data if isinstance(data, dict) else None


def save_deep_heat(season: "SeasonContext", board: RankBoard, now: int, job_id: str = "") -> None:
    """三栏都满时写这一季的公共榜单（精排热度），没满另存 partial，空结果什么都不写。"""
    record = _board_record(board, now)
    # 可见位置保持不变，未上榜的屏蔽词条排在其余候选之后。
    from backend.lib import config, manual_lists
    n = config.DASHBOARD_RANK_COUNT
    tail = record["animes"][n:]
    tail.sort(key=lambda row: len(row) > 2 and manual_lists.ban_status(row[2]) == "hard")
    record["animes"][n:] = tail
    if not record["animes"] and not record["males"] and not record["females"]:
        return
    # 只有三栏都满才写公共榜单；没满的这一轮另存到 cache/heat/partial/，
    # 提交的人凭 jobId 看（/api/board?jobId=、/api/poster?jobId=）。
    if not is_full(record):
        side = partial_path(season, job_id) or partial_path(season, f"t{int(now)}")
        try:
            _write_json(side, record)
        except OSError as exc:
            print(f"[精排热度] 另存失败: {exc}", flush=True)
        print(f"[精排热度] {season.db_key} 这一轮没满（{board_counts(record)}），"
              f"不写公共榜单；结果另存 {side}", flush=True)
        return
    try:
        _write_json(season.deep_heat_path, record)
    except OSError as exc:
        print(f"[精排热度] 写入失败: {exc}", flush=True)


def latest_deep_heat(season: "SeasonContext") -> dict | None:
    """这一季保存的精排（cache/heat/deep_heat_{年}_{月}.json）。没有就 None。"""
    path = season.deep_heat_path
    if not os.path.exists(path):
        return None
    try:
        with open(path, encoding="utf-8") as fh:
            data = json.load(fh)
    except (OSError, json.JSONDecodeError):
        return None
    if isinstance(data, dict) and (data.get("animes") or data.get("males") or data.get("females")):
        return data
    return None
