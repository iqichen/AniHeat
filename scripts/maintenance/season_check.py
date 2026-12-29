"""季度体检：季度结束后跑一遍番剧 + 角色热度，列出要人工看的条目，不改库、不改榜。

用法（项目目录）：python -m scripts.maintenance.season_check 2026年4月
输出：cache/reports/season_check_{季}.txt，同时打印。三类：
  1. 别名占比高：某个别名（非官名）贡献了 ≥ SHARE_RISK 的热度，可能是撞名污染；
  2. 热度可疑：角色热度比自己番的热度还高，或冷番（评分人数少）的角色热度很高；
  3. 漏了人气角色：本季热度前列的番，Bangumi 主角没挂出场 / 没性别 / 不在库里。
"""
from __future__ import annotations

import json
import os
import sys
import urllib.request

from backend.version import USER_AGENT
from backend.db_v2.metrics import load_latest_metrics
from backend.db_v2.v2_schema import open_v2
from backend.lib.db import ANIME_DB
from backend.db_v2.v2_schema import season_key
from scripts.maintenance.season_analysis import OUT_DIR, run_season

SHARE_RISK = 0.3            # 别名热度占比达到这个就列出来（低于 30% 的不列）
COLD_VOTES = 2000           # 评分人数低于这个算冷番
COLD_HEAT = 3_000_000       # 冷番角色热度高于这个就可疑（300 万）
TOP_ANIME = 12              # 查漏只看番剧热度前几名
MIN_ANIME_HEAT = 10_000_000 # 且番剧热度至少 1000 万（冷番主角没挂不值得补）
BGM_API = "https://api.bgm.tv/v0/subjects/{}/characters"


def _bgm_mains(bgm_id: int) -> list[dict]:
    req = urllib.request.Request(BGM_API.format(bgm_id), headers={"User-Agent": USER_AGENT})
    try:
        with urllib.request.urlopen(req, timeout=20) as r:
            return [c for c in json.load(r) if c.get("relation") == "主角"]
    except Exception:
        return []


def check(label: str) -> list[str]:
    run = run_season(label)
    with open_v2(ANIME_DB, readonly=True) as db:
        return _check_season(db, run, label)


def _check_season(db, run, label):
    lines = [f"季度体检 {label}"]

    anime, chars, shares = run
    anime_score = {e.ip_id: e for e in anime if "SENSITIVE" not in e.flags}
    titles = dict(db.execute("SELECT anime_id, coalesce(name_cn,name_jp) FROM anime"))
    lines.append("\n【1 别名占比高】")
    for c in chars:
        for alias, share in shares(c).items():
            if share >= SHARE_RISK:
                lines.append(f"  {c.title}《{titles[c.anime_id]}》 别名「{alias}」占 {share:.0%}，热度 {c.score/1e4:.0f}万")

    lines.append("\n【2 热度可疑】")
    votes_by_anime = {r["anime_id"]: r["bgm_votes"] for r in load_latest_metrics(db, include_ip=False)}
    for c in chars:
        if c.score <= 0:
            continue
        votes = votes_by_anime.get(c.anime_id)
        work = anime_score.get(c.ip_id)
        if work and work.score and c.score > work.score:
            lines.append(f"  {c.title}《{work.title}》 角色 {c.score/1e4:.0f}万 > 番剧 {work.score/1e4:.0f}万")
        elif votes is not None and votes < COLD_VOTES and c.score > COLD_HEAT:
            lines.append(f"  {c.title}《{titles[c.anime_id]}》 冷番（{votes} 人评分）角色却有 {c.score/1e4:.0f}万")

    lines.append("\n【3 漏了人气角色】")
    for work in anime[:TOP_ANIME]:
        bid, a_name = work.bgm_id, work.title
        if not bid or work.score < MIN_ANIME_HEAT:
            continue
        linked = {r[0] for r in db.execute("SELECT bgm_char_id FROM appearance JOIN character USING(char_id) "
                                           "WHERE anime_id=?", (work.anime_id,))}
        for ch in _bgm_mains(bid):
            row = db.execute("select name_cn, gender from character where bgm_char_id=?", (ch["id"],)).fetchone()
            if row is None:
                lines.append(f"  《{a_name}》 {ch['name']}（{ch['id']}）不在库里")
            elif ch["id"] not in linked:
                lines.append(f"  《{a_name}》 {row[0] or ch['name']}（{ch['id']}）在库里但没挂这部番的出场")
            elif row[1] == "U":
                lines.append(f"  《{a_name}》 {row[0] or ch['name']}（{ch['id']}）没有性别")
    return lines


def main(argv: list[str]) -> None:
    if not argv:
        print(__doc__)
        return
    label = argv[0]
    lines = check(label)
    os.makedirs(OUT_DIR, exist_ok=True)
    path = os.path.join(OUT_DIR, f"season_check_{season_key(label)}.txt")
    with open(path, "w", encoding="utf-8") as f:
        f.write("\n".join(lines) + "\n")
    print("\n".join(lines))
    print(f"\n已写入 {path}")


if __name__ == "__main__":
    main(sys.argv[1:])
