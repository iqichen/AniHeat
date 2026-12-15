"""只重算一季里指定的几个角色，结果并回这一季保存的角色榜（cache/heat/deep_heat_*.json）。

搜索和计分走网站同一套（runner.run_ranking，scope=char，只精排 --chars 里的角色）：
- 灰名单 / ≤2 字名拼「胜出词 角色名」，胜出词读这一季热度报告里的（report.saved_winning_terms；报告里没有的番用 IP 名）；
  其他角色直接搜官名，手动别名照旧搜「胜出词 别名」，挖 tag、片段黑名单、heat_scale 都是当前规则。
- 出榜规则同整跑：rank_char.board_rows（按角色去重 pick_appearances、受限番剧前 N 与补位 limit_char_board）。
  别的角色用存下的热度，不重算。
和整跑的差别（所以只适合规则只动了这几个角色时用）：
- 不跑番剧精排，「番剧视频补进角色」（absorb_anime_videos）这一项没有；
- 3 部以上番共用的泛用 tag 只在这几个角色之间判；
- 整跑时被受限规则拿掉、不在存档榜上的角色不会被补回来；
- 不写热度报告（整季报告保持上次整跑的）。
角色候选和整跑一样用 default_char_picks（库里能上榜的角色全勾，番没勾也算）。

用法（默认只打印，--yes 才写；写前备份到 cache/heat/backup/）：
  python -m maint.recompute_chars 2021-01 72144 72145
  python -m maint.recompute_chars 2021-01 72144 --yes
"""
from __future__ import annotations

import argparse
import asyncio
import os
import shutil
import types

from backend.animedb.catalog_sync import rows_for_season
from backend.lib import common, config, timeutil
from backend.rank import runner
from backend.rank.heat_cache import _write_json, latest_deep_heat
from backend.rank.rank_char import board_rows
from backend.rank.report import saved_winning_terms
from backend.rank.run_state import RankRun
from backend.rank.season import SeasonContext
from backend.server import boards
from backend.server.jobs import apply_form, default_char_picks

GENDERS = (("males", "男"), ("females", "女"))


def _season(label: str) -> SeasonContext:
    """「2021-01」或「2021年1月」。"""
    if "-" in label:
        y, m = label.split("-")
        return SeasonContext.of(int(y), int(m))
    return SeasonContext.from_label(label)


def recompute(label: str, char_ids: set[int]) -> tuple[dict, dict, list]:
    """返回 (旧榜, 新榜, 重算的角色)。不写盘。"""
    season = _season(label)
    old = latest_deep_heat(season)
    if not old:
        raise SystemExit(f"{label} 没有保存的榜单")
    rows = rows_for_season(season.key)
    items = [{"title": r["title"], "compute": r["compute"]} for r in boards.catalog_rows(rows, current=not season.history)]
    included, _ = apply_form(items, rows)
    run = RankRun(season=season, rows=rows, included=included, common_names=common.attach_common_names(rows),
                  scope="char", save_board=False, write_report=False,
                  char_picks=default_char_picks(rows),   # 和整跑一样：没勾的番，角色也算
                  only_char_ids=set(char_ids), fast_terms=saved_winning_terms(season))
    asyncio.run(runner.run_ranking(run))
    done = [c for c in run.board.chars.values() if c.char_id in char_ids]
    by_key = {(c.anime_name, c.official_name): c for c in run.board.all_cast}
    new = dict(old)
    for col, gender in GENDERS:
        pool = list(done)
        for name, score, anime in old.get(col) or []:
            c = by_key.get((anime, name))
            if c is not None and c.char_id in char_ids:
                continue   # 重算过的用新热度
            pool.append(types.SimpleNamespace(
                official_name=name, anime_name=anime, score=float(score), gender=gender,
                valid_videos=config.CHAR_MIN_VIDEOS,
                bgm_id=getattr(c, "bgm_id", None), char_id=getattr(c, "char_id", None)))
        new[col] = [[n, int(info["score"]), str(info.get("anime") or "")]
                    for n, info in board_rows(pool, gender, run.restricted_off_board)]
    return old, new, done


def main() -> None:
    ap = argparse.ArgumentParser()
    ap.add_argument("season", help="如 2021-01")
    ap.add_argument("chars", nargs="+", type=int, help="角色 id（character.bgm_char_id）")
    ap.add_argument("--yes", action="store_true", help="写回 deep_heat（默认只打印）")
    a = ap.parse_args()
    ids = set(a.chars)
    old, new, done = recompute(a.season, ids)
    names = {c.official_name for c in done}
    for c in done:
        print(f"[重算] {c.official_name}《{c.anime_name}》热度 {int(c.score):,}，有效视频 {getattr(c, 'valid_videos', 0)}，胜出词 {c.anime_term}")
    for col, _ in GENDERS:
        rank = lambda rows: {(r[0], r[2]): (i + 1, r[1]) for i, r in enumerate(rows)}
        o, n = rank(old.get(col) or []), rank(new[col])
        for key in sorted(set(o) | set(n), key=lambda k: (n.get(k) or (999, 0))[0]):
            if key[0] in names or o.get(key, (0,))[0] != n.get(key, (0,))[0]:
                f = lambda x: f"#{x[0]} {x[1]:,}" if x else "—"
                print(f"{col} {key[0]}《{key[1]}》 {f(o.get(key))} → {f(n.get(key))}")
    if not a.yes:
        print("只打印，没写。确认后加 --yes。")
        return
    season = _season(a.season)
    path = season.deep_heat_path
    bak = os.path.join(os.path.dirname(path), "backup")
    os.makedirs(bak, exist_ok=True)
    shutil.copy2(path, os.path.join(bak, f"{os.path.basename(path)}.{timeutil.now().strftime('%Y%m%d_%H%M%S')}"))
    new["time"] = timeutil.now().isoformat(timespec="seconds")
    _write_json(path, new)
    print(f"已写 {path}")


if __name__ == "__main__":
    main()
