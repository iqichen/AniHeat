"""季度榜单导入。python -m backend.heat_index.importer --all"""
from __future__ import annotations

import argparse
import hashlib
import json
import re
from collections import defaultdict
from functools import lru_cache
from pathlib import Path

from backend.lib import common, db, timeutil

from .percentiles import compute_season_percentiles
from .resolver import Resolver
from .schema import read_write

HEAT_DIR = Path(db.CACHE_DIR) / "heat"
_FILENAME = re.compile(r"deep_heat_([0-9]{4})_(01|04|07|10)\.json")
_GENDERS = {"males": "M", "females": "F"}


def _text(value):
    return isinstance(value, str) and bool(value.strip())


def _validate(data):
    if not isinstance(data, dict) or not _text(data.get("time")) or not timeutil.parse(data["time"]):
        raise ValueError("缺少有效的 ISO 时间 time")
    for key in ("animes", "males", "females"):
        if not isinstance(data.get(key), list):
            raise ValueError(f"{key} 必须为数组")
        for rank, row in enumerate(data[key], 1):
            prefix = f"{key} 第 {rank} 行"
            lengths = (2, 3) if key == "animes" else (3,)
            if not isinstance(row, list) or len(row) not in lengths:
                raise ValueError(f"{prefix} 格式错误")
            if not _text(row[0]) or type(row[1]) is not int or not -(2**63) <= row[1] < 2**63:
                raise ValueError(f"{prefix} 需要非空名称和整数分数")
            if key != "animes":
                if not _text(row[2]):
                    raise ValueError(f"{prefix} 缺少番名")
            elif len(row) == 3:
                bid = row[2]
                if bid is None or bid == "":
                    row[2] = None
                elif type(bid) in (int, str) and str(bid).isdecimal() and int(bid) < 2**63:
                    row[2] = int(bid) or None
                else:
                    raise ValueError(f"{prefix} bgm_id 无效")


def _ranked(rows):
    pcts = compute_season_percentiles([row[1] for row in rows])
    for rank, (row, pct) in enumerate(zip(rows, pcts), 1):
        yield rank, row, pct


def _resolve(season, data, resolver):
    titles = defaultdict(set)
    anime_rows, char_rows = [], []
    for rank, row, pct in _ranked(data["animes"]):
        title, score = row[:2]
        match = resolver.resolve_anime(season, title, *row[2:])
        key = common.global_clean(title)
        if key:
            titles[key].add(match)
        bid, ip, status = match
        anime_rows.append((rank, bid, ip, title, score, pct, status))
    for key, gender in _GENDERS.items():
        for rank, (name, score, title), pct in _ranked(data[key]):
            cid, bid, ip, status = resolver.resolve_char(season, name, title, titles)
            char_rows.append((gender, rank, cid, bid, ip, name, title, score, pct, status))
    return anime_rows, char_rows


def _stats(con, board_id, skipped):
    row = con.execute("""
        SELECT board_id, season, captured_at, source_hash, is_current,
               anime_count, male_count, female_count,
               male_count + female_count AS char_count,
               (SELECT count(*) FROM season_anime_rank WHERE board_id=b.board_id
                   AND match_status IN ('exact','alias')) AS anime_matched,
               (SELECT count(*) FROM season_char_rank WHERE board_id=b.board_id
                   AND match_status IN ('exact','alias')) AS char_matched
        FROM season_board b WHERE board_id=?
    """, (board_id,)).fetchone()
    return dict(row, skipped=skipped, imported=not skipped)


def _import(path, con, get_resolver):
    match = _FILENAME.fullmatch(path.name)
    if not match:
        raise ValueError(f"季度文件名无效 {path}")
    season = f"{match[1]}-{match[2]}"
    raw = path.read_bytes()
    digest = hashlib.sha256(raw).hexdigest()
    try:
        data = json.loads(raw)
        _validate(data)
    except ValueError as exc:
        raise ValueError(f"{path} {exc}") from exc

    def existing():
        return con.execute(
            "SELECT board_id FROM season_board WHERE season=? AND source_hash=?",
            (season, digest),
        ).fetchone()

    old = existing()
    if old:
        return _stats(con, old[0], True)
    anime, chars = _resolve(season, data, get_resolver())
    with con:
        # 等待写锁期间可能已有另一进程完成同一份导入。
        con.execute("BEGIN IMMEDIATE")
        old = existing()
        if old:
            return _stats(con, old[0], True)
        con.execute("UPDATE season_board SET is_current=0 WHERE season=? AND is_current=1", (season,))
        board_id = con.execute("""
            INSERT INTO season_board
              (season,captured_at,source_hash,source_file,anime_count,male_count,female_count,indexed_at)
            VALUES (?,?,?,?,?,?,?,?)
        """, (season, data["time"], digest, str(path), len(anime), len(data["males"]),
              len(data["females"]), timeutil.iso())).lastrowid
        con.executemany("""
            INSERT INTO season_anime_rank
              (board_id,rank,bgm_id,ip_id,title_raw,score,season_pct,match_status)
            VALUES (?,?,?,?,?,?,?,?)
        """, ((board_id, *row) for row in anime))
        con.executemany("""
            INSERT INTO season_char_rank
              (board_id,gender,rank,char_id,bgm_id,ip_id,char_raw,anime_raw,score,season_pct,match_status)
            VALUES (?,?,?,?,?,?,?,?,?,?,?)
        """, ((board_id, *row) for row in chars))
        return _stats(con, board_id, False)


def import_season_file(path, *, index_db=None, anime_db=None) -> dict:
    with read_write(index_db) as con:
        return _import(Path(path), con, lambda: Resolver(anime_db))


def import_all_seasons(heat_dir=HEAT_DIR, *, index_db=None, anime_db=None) -> dict:
    paths = sorted(p for p in Path(heat_dir).iterdir() if _FILENAME.fullmatch(p.name) and p.is_file())

    @lru_cache(maxsize=1)
    def get_resolver():
        return Resolver(anime_db)

    with read_write(index_db) as con:
        results = [_import(path, con, get_resolver) for path in paths]
    imported = sum(r["imported"] for r in results)
    skipped = len(paths) - imported
    summary = dict(imported=imported, skipped=skipped, seasons=results)
    print(f"扫描 {len(paths)} 季，导入 {imported} 季，跳过 {skipped} 季。对账含跳过的源文件。")
    for key, label in (("anime", "番剧"), ("char", "角色")):
        total = sum(r[f"{key}_count"] for r in results)
        matched = sum(r[f"{key}_matched"] for r in results)
        rate = matched / total if total else 0.0
        summary[f"{key}_count"] = total
        summary[f"{key}_matched"] = matched
        summary[f"{key}_match_rate"] = rate
        print(f"{label}匹配 {matched}/{total}（{rate:.2%}），未匹配 {total - matched}")
    return summary


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description="导入 AniHeat 季度榜")
    parser.add_argument("--all", action="store_true", required=True)
    parser.add_argument("--heat-dir", default=HEAT_DIR)
    parser.add_argument("--index-db")
    parser.add_argument("--anime-db")
    args = parser.parse_args()
    import_all_seasons(args.heat_dir, index_db=args.index_db, anime_db=args.anime_db)
