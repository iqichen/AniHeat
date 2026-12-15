"""季度体检：季度结束后跑一遍番剧 + 角色热度，列出要人工看的条目，不改库、不改榜。

用法（项目目录）：python -m maint.season_check 2026年4月
输出：cache/maint/体检_{季}.txt，同时打印。三类：
  1. 别名占比高：某个别名（非官名）贡献了 ≥ SHARE_RISK 的热度，可能是撞名污染；
  2. 热度可疑：角色热度比自己番的热度还高，或冷番（评分人数少）的角色热度很高；
  3. 漏了人气角色：本季热度前列的番，Bangumi 主角没挂出场 / 没性别 / 不在库里。
"""
from __future__ import annotations

import json
import os
import sqlite3
import sys
import urllib.request

from backend.lib.db import ANIME_DB
from maint._run import OUT_DIR, alias_shares, run_season, videos_of

SHARE_RISK = 0.3            # 别名热度占比达到这个就列出来（低于 30% 的不列）
COLD_VOTES = 2000           # 评分人数低于这个算冷番
COLD_HEAT = 3_000_000       # 冷番角色热度高于这个就可疑（300 万）
TOP_ANIME = 12              # 查漏只看番剧热度前几名
MIN_ANIME_HEAT = 10_000_000 # 且番剧热度至少 1000 万（冷番主角没挂不值得补）
BGM_API = "https://api.bgm.tv/v0/subjects/{}/characters"


def _bgm_mains(bgm_id: int) -> list[dict]:
    req = urllib.request.Request(BGM_API.format(bgm_id), headers={"User-Agent": "fjsys-maint/1.0"})
    try:
        with urllib.request.urlopen(req, timeout=20) as r:
            return [c for c in json.load(r) if c.get("relation") == "主角"]
    except Exception:
        return []


def check(label: str) -> list[str]:
    run = run_season(label)
    db = sqlite3.connect(f"file:{ANIME_DB}?mode=ro", uri=True)   # 整个体检共用一个只读连接
    lines = [f"季度体检 {label}"]

    anime_score = {}
    for name, info in run.board.animes:
        bid = (run.board.catalog.get(name) or {}).get("bgm_id")
        anime_score[bid] = (name, float(info["score"]))

    lines.append("\n【1 别名占比高】")
    for c in sorted(run.board.chars.values(), key=lambda c: -c.score):
        others = [a for a in c.aliases if a != c.official_name]
        if not others or c.score <= 0:
            continue
        for alias, share in alias_shares(videos_of(c.weighted_videos), others).items():
            if share >= SHARE_RISK:
                lines.append(f"  {c.official_name}《{c.anime_name}》 别名「{alias}」占 {share:.0%}，热度 {c.score/1e4:.0f}万")

    lines.append("\n【2 热度可疑】")
    for c in sorted(run.board.chars.values(), key=lambda c: -c.score):
        if c.score <= 0:
            continue
        votes = (db.execute("select coalesce(bgm_votes,0) from anime where bgm_id=?", (c.bgm_id,)).fetchone() or [0])[0]
        a_name, a_score = anime_score.get(c.bgm_id, ("", 0.0))
        if a_score and c.score > a_score:
            lines.append(f"  {c.official_name}《{c.anime_name}》 角色 {c.score/1e4:.0f}万 > 番剧 {a_score/1e4:.0f}万")
        elif votes < COLD_VOTES and c.score > COLD_HEAT:
            lines.append(f"  {c.official_name}《{c.anime_name}》 冷番（{votes} 人评分）角色却有 {c.score/1e4:.0f}万")

    lines.append("\n【3 漏了人气角色】")
    for bid, (a_name, _) in sorted(anime_score.items(), key=lambda x: -x[1][1])[:TOP_ANIME]:
        if not bid or anime_score[bid][1] < MIN_ANIME_HEAT:
            continue
        linked = {r[0] for r in db.execute("select bgm_char_id from appearance where bgm_id=?", (bid,))}
        for ch in _bgm_mains(bid):
            row = db.execute("select name_cn, gender from character where bgm_char_id=?", (ch["id"],)).fetchone()
            if row is None:
                lines.append(f"  《{a_name}》 {ch['name']}（{ch['id']}）不在库里")
            elif ch["id"] not in linked:
                lines.append(f"  《{a_name}》 {row[0] or ch['name']}（{ch['id']}）在库里但没挂这部番的出场")
            elif not row[1]:
                lines.append(f"  《{a_name}》 {row[0] or ch['name']}（{ch['id']}）没有性别")
    db.close()
    return lines


def main(argv: list[str]) -> None:
    if not argv:
        print(__doc__)
        return
    label = argv[0]
    lines = check(label)
    os.makedirs(OUT_DIR, exist_ok=True)
    path = os.path.join(OUT_DIR, f"体检_{label}.txt")
    with open(path, "w", encoding="utf-8") as f:
        f.write("\n".join(lines) + "\n")
    print("\n".join(lines))
    print(f"\n已写入 {path}")


if __name__ == "__main__":
    main(sys.argv[1:])
