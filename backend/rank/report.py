"""热度报告：每个名字的翻页和贡献热度，加上建议写入、建议拿掉的别名。"""
from __future__ import annotations

import datetime
import os
import re
import time
import unicodedata
from typing import TYPE_CHECKING

from backend.lib import timeutil
from backend.rank.run_state import FRAGMENT_REASON
from backend.lib.config import (
    ALIAS_ADD_SHARE,
    ALIAS_ANIME_TRIM_SHARE,
    REPORT_CLASH_MIN_HITS,
    REPORT_FRAGMENT_MIN_HITS,
    ALIAS_SEASON_PERCENTILE,
    ALIAS_TRIM_SHARE,
)

if TYPE_CHECKING:
    from backend.rank.run_state import RankRun


def _width(text: str) -> int:
    """记事本里的显示宽度：中日文全角字算 2 格，其余算 1 格。"""
    return sum(2 if unicodedata.east_asian_width(ch) in ("W", "F") else 1 for ch in str(text))


def _pad(text: str, width: int, right: bool) -> str:
    gap = " " * max(0, width - _width(text))
    return gap + text if right else text + gap


def _table(headers: list[str], rows: list[list[str]], right: set[int]) -> list[str]:
    """列间空两格，数字列右对齐。最后一列是名字，不补空格。"""
    widths = [max(_width(head), *(_width(row[i]) for row in rows)) for i, head in enumerate(headers)]
    last = len(headers) - 1

    def line(cells: list[str]) -> str:
        parts = []
        for i, cell in enumerate(cells):
            if i == last and i not in right:
                parts.append(str(cell))
            else:
                parts.append(_pad(str(cell), widths[i], i in right))
        return "  ".join(parts).rstrip()

    rule = "  ".join("-" * w for w in widths[:last]) + ("  " + "-" * min(widths[last], 24) if last >= 0 else "")
    return [line(headers), rule.rstrip(), *(line(row) for row in rows)]


def _rank_line(pool: list[float], pct: float) -> tuple[int, float]:
    """从热到冷排，第 pct% 那个角色的名次（1 起算）和热度。"""
    ordered = sorted(pool, reverse=True)
    count = len(ordered)
    if count == 0:
        return 0, 0.0
    rank = min(count, max(1, int(round(count * pct / 100.0))))
    return rank, ordered[rank - 1]


def _rank_percent(heat: float, pool: list[float]) -> float:
    """从热到冷的排位。最热接近 100/人数，比所有人都冷是 100。数字越小越靠前。"""
    count = len(pool)
    if count == 0:
        return 0.0
    hotter = sum(1 for value in pool if value > heat)
    return 100.0 * min(count, hotter + 1) / count


def _share(heat: float, total: float) -> float:
    return heat / total if total > 0 else 0.0


def _clash_names(hits: list[tuple[str, str, int]]) -> str:
    """同一部番只写一次番名。"""
    grouped: dict[str, list[str]] = {}
    for anime, char, _count in sorted(hits, key=lambda item: (item[0], item[1])):
        names = grouped.setdefault(anime, [])
        if char not in names:
            names.append(char)
    return "；".join(f"《{anime}》" + "、".join(names) for anime, names in grouped.items())


def write_season_report(run: "RankRun", now: datetime.datetime | None = None) -> bool:
    """写成 cache/reports/热度报告_{季度}.txt。0 条的栏目只留标题。"""
    now = now or timeutil.now()
    catalog = run.board.catalog or {}
    animes = [(name, data) for name, data in catalog.items() if data.get("name_rows")]
    animes.sort(key=lambda item: (-int(item[1].get("eval_heat") or 0), item[0]))
    chars = [c for c in run.board.chars.values() if getattr(c, "_name_rows", None)]
    chars.sort(key=lambda char: (-int(getattr(char, "score", 0) or 0), char.anime_name, char.official_name))
    pool = [float(getattr(c, "_attr_heat", 0) or 0) for c in chars]
    if not pool:
        pool = [sum(float(row["heat"]) for row in data.get("name_rows") or []) for _name, data in animes]

    def num(value) -> str:
        return f"{int(round(value or 0)):,}"

    line_rank, line_heat = _rank_line(pool, ALIAS_SEASON_PERCENTILE)

    def pct_text(heat: float) -> str:
        return f"{_rank_percent(heat, pool):.1f}"

    def passed(heat: float) -> bool:
        return float(heat) >= line_heat

    def share_text(heat: float, total: float) -> str:
        return f"{_share(heat, total):.1%}"

    kind_rank = {"胜出词": 0, "搜索词": 1, "官名": 0, "手动": 1, "挖到": 2}
    add_chars = []
    trim = []
    for char in chars:
        total = float(getattr(char, "_attr_heat", 0) or 0)
        for row in char._name_rows:
            heat = float(row["heat"])
            share = _share(heat, total)
            if row["kind"] == "挖到" and share >= ALIAS_ADD_SHARE and passed(heat):
                add_chars.append((heat, share, char, row))
            if row["kind"] == "手动" and (not passed(heat) or share < ALIAS_TRIM_SHARE):
                trim.append((heat, share, char, row))
    add_chars.sort(key=lambda item: (-item[0], item[2].anime_name, item[2].official_name, item[3]["name"]))
    trim.sort(key=lambda item: (item[0], item[2].anime_name, item[2].official_name, item[3]["name"]))

    add_anime = []
    for name, data in animes:
        total = sum(float(row["heat"]) for row in data.get("name_rows") or [])
        for cand in run.anime_alias_cands.get(name) or []:
            tag, hits = cand[0], cand[1]
            heat = float(cand[3] if len(cand) > 3 else 0)
            share = _share(heat, total)
            if share >= ALIAS_ADD_SHARE and passed(heat):
                add_anime.append((heat, share, name, tag, hits))
    add_anime.sort(key=lambda item: (-item[0], item[2], item[3]))

    trim_anime = []
    for name, data in animes:
        total = sum(float(row["heat"]) for row in data.get("name_rows") or [])
        official = {data.get("search_name") or "", name}
        aliases = {str(alias) for alias in (data.get("aliases") or []) if str(alias) not in official}
        for row in data.get("name_rows") or []:
            if row["name"] not in aliases:
                continue
            heat = float(row["heat"])
            share = _share(heat, total)
            if share < ALIAS_ANIME_TRIM_SHARE:
                trim_anime.append((heat, share, name, row))
    trim_anime.sort(key=lambda item: (item[0], item[2], item[3]["name"]))

    clash: dict[str, list[tuple[str, str, int]]] = {}
    for (anime_name, char_name), blocked in run.blocked_tags.items():
        for tag, reason, n in blocked:
            if str(reason).startswith("同番撞名"):
                clash.setdefault(str(tag), []).append((anime_name, char_name, int(n)))
    clash_all = sorted(clash.items(), key=lambda item: (-sum(hit[2] for hit in item[1]), item[0]))
    # 只列合计出现够多的；少的多半是 CP 名、组合名，不显示（条数标在标题里）
    clash_rows = [item for item in clash_all if sum(hit[2] for hit in item[1]) >= REPORT_CLASH_MIN_HITS]

    frag: dict[str, list[tuple[str, str, int]]] = {}
    for (anime_name, char_name), blocked in run.blocked_tags.items():
        for tag, reason, n in blocked:
            if str(reason).startswith(FRAGMENT_REASON):
                frag.setdefault(str(tag), []).append((anime_name, char_name, int(n)))
    frag_all = sorted(frag.items(), key=lambda item: (-sum(hit[2] for hit in item[1]), item[0]))
    # 格式同「同番撞名」，只列合计出现够多的；判错的（真不是别人官名的一段）写进 character.aliases
    frag_rows = [item for item in frag_all if sum(hit[2] for hit in item[1]) >= REPORT_FRAGMENT_MIN_HITS]

    def head(title: str) -> None:
        lines.append("")
        lines.append(title)
        lines.append("－" * 28)

    secs = time.time() - run.stats["start"] if "start" in run.stats else 0
    lines = [
        f"热度报告 · {run.season.stamp}",
        (
            f"{now.strftime('%Y-%m-%d %H:%M')}    "
            f"番剧 {len(animes)} 部 · 角色 {len(chars)} 个 · "
            f"请求 {int(run.stats.get('requests', 0))} 次 · {secs / 60:.0f} 分钟"
        ),
        (
            f"建议增加：挖到的别名要占比 ≥ {ALIAS_ADD_SHARE:.0%}，并且热度达到从热到冷第 {ALIAS_SEASON_PERCENTILE:.0f}% 的精排角色"
            f"（本季 {num(line_heat)}，第 {line_rank}/{len(pool) or 0} 名）。"
            f"建议精简：手动别名低于这条线，或占比 < {ALIAS_TRIM_SHARE:.0%}。"
            f"番剧别名占比 < {ALIAS_ANIME_TRIM_SHARE:.0%}。"
        ),
    ]
    head(f"建议增加 · 角色别名    {len(add_chars)} 条")
    if add_chars:
        lines.extend(_table(
            ["贡献热度", "占比", "P", "角色"],
            [[num(heat), f"{share:.1%}", pct_text(heat), f"《{char.anime_name}》{char.official_name}  {row['name']}"]
             for heat, share, char, row in add_chars],
            {0, 1, 2},
        ))
    head(f"建议增加 · 番剧别名    {len(add_anime)} 条")
    if add_anime:
        lines.extend(_table(
            ["首页热度", "占比", "P", "番剧"],
            [[num(heat), f"{share:.1%}", pct_text(heat), f"《{name}》  {tag}    首页 {num(hits)} 次"]
             for heat, share, name, tag, hits in add_anime],
            {0, 1, 2},
        ))
    head(f"建议增加 · 同番撞名    {len(clash_rows)} 条（出现 ≥ {REPORT_CLASH_MIN_HITS}，共 {len(clash_all)} 条）")
    if clash_rows:
        lines.extend(_table(
            ["出现", "别名"],
            [[num(sum(hit[2] for hit in hits)), f"{tag}    {_clash_names(hits)}"]
             for tag, hits in clash_rows],
            {0},
        ))
    head(f"建议增加 · 同ip角色简称    {len(frag_rows)} 条（出现 ≥ {REPORT_FRAGMENT_MIN_HITS}，共 {len(frag_all)} 条）")
    if frag_rows:
        lines.extend(_table(
            ["出现", "别名"],
            [[num(sum(hit[2] for hit in hits)), f"{tag}    {_clash_names(hits)}"]
             for tag, hits in frag_rows],
            {0},
        ))
    head(f"建议精简 · 手动别名    {len(trim)} 条")
    if trim:
        lines.extend(_table(
            ["贡献热度", "占比", "P", "角色"],
            [[num(heat), f"{share:.1%}", pct_text(heat), f"《{char.anime_name}》{char.official_name}  {row['name']}"]
             for heat, share, char, row in trim],
            {0, 1, 2},
        ))
    head(f"建议精简 · 番剧别名    {len(trim_anime)} 条")
    if trim_anime:
        lines.extend(_table(
            ["贡献热度", "占比", "P", "番剧"],
            [[num(heat), f"{share:.1%}", pct_text(heat), f"《{name}》  {row['name']}"]
             for heat, share, name, row in trim_anime],
            {0, 1, 2},
        ))

    head(f"全部明细 · 番剧    {len(animes)} 部")
    for name, data in animes:
        rows = sorted(data.get("name_rows") or [], key=lambda row: (kind_rank.get(row["kind"], 9), -float(row["heat"]), row["name"]))
        total = sum(float(row["heat"]) for row in rows)
        lines += ["", f"《{name}》    热度 {num(data.get('eval_heat'))}"]
        lines.extend(_table(
            ["来源", "翻页", "搜回", "计入", "贡献热度", "占比", "P", "名字"],
            [[row["kind"], num(row["pages"]), num(row["fetched"]), num(row["counted"]),
              num(row["heat"]), share_text(row["heat"], total), pct_text(row["heat"]), row["name"]]
             for row in rows],
            {1, 2, 3, 4, 5, 6},
        ))

    head(f"全部明细 · 角色    {len(chars)} 个")
    grouped: dict[str, list] = {}
    for char in chars:
        grouped.setdefault(char.anime_name, []).append(char)
    anime_heat = {name: int(data.get("eval_heat") or 0) for name, data in animes}
    for anime_name, group in sorted(grouped.items(), key=lambda item: (-anime_heat.get(item[0], 0), -max(int(getattr(c, "score", 0) or 0) for c in item[1]), item[0])):
        lines.append("")
        lines.append(f"《{anime_name}》")
        for char in sorted(group, key=lambda c: -int(getattr(c, "score", 0) or 0)):
            rows = sorted(char._name_rows, key=lambda row: (kind_rank.get(row["kind"], 9), -float(row["heat"]), row["name"]))
            total = float(getattr(char, "_attr_heat", 0) or 0)
            lines += ["", f"  {char.official_name}    热度 {num(getattr(char, 'score', 0))}"]
            lines.extend("  " + line for line in _table(
                ["来源", "翻页", "搜回", "计入", "贡献热度", "占比", "P", "名字"],
                [[row["kind"], num(row["pages"]), num(row["fetched"]), num(row["counted"]),
                  num(row["heat"]), share_text(row["heat"], total), pct_text(row["heat"]), row["name"]]
                 for row in rows],
                {1, 2, 3, 4, 5, 6},
            ))
    path = run.season.report_path
    try:
        os.makedirs(os.path.dirname(path), exist_ok=True)
        with open(path, "w", encoding="utf-8") as handle:
            handle.write("\n".join(lines).rstrip() + "\n")
    except OSError as exc:
        print(f"[热度报告] 写入失败: {exc}", flush=True)
        return False
    return True


def saved_winning_terms(season) -> dict[str, str]:
    """读这一季热度报告「全部明细 · 番剧」里每部番的胜出词（番名 → 词）。只有进了番剧精排的番有。没有报告返回空。"""
    path = season.report_path
    out: dict[str, str] = {}
    if not os.path.exists(path):
        return out
    anime = None
    with open(path, encoding="utf-8") as fh:
        for line in fh:
            if line.startswith("全部明细 · 角色"):
                break
            m = re.match(r"^《(.+)》\s+热度 [\d,]+\s*$", line)
            if m:
                anime = m.group(1)
                continue
            m = re.match(r"^胜出词\s+[\d,]+\s+[\d,]+\s+[\d,]+\s+[\d,]+\s+[\d.]+%\s+[\d.]+\s+(.+?)\s*$", line)
            if m and anime and anime not in out:
                out[anime] = m.group(1)
    return out
