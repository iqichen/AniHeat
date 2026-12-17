"""给 anime.ip_order 重新编号。分类规则见本文件说明和 data/ip_order_lists.json。

正篇 = TV、正篇剧场版、≥ 6 集的网络番；sequel_label 里的作品直接算正篇。
不编号（NULL）= 总集篇 / 剪辑版 / 新编集版、衍生短篇（小剧场、迷你、休息时间…）、带短篇 tag 的、整个泡面番系列（含剧场版）。
每个 IP 按开播日连续编 1..n。只看库里的数据，不查 Bangumi。

分类只看点名表 data/ip_order_lists.json（按 bgm_id）：main_force 强制正篇，null 不编号，其余都算正篇。
下面的名字正则 / tag / 集数规则（suggest）只给出「建议复核」候选写进明细，不会自己改分类。
新进库的总集篇、短篇要上 null 表，看明细里的建议加。

用法（项目目录）：
  python -m scripts.maintenance.ip_order_plan            # dry-run：打印统计，明细写 cache/reports/ip_order_plan.txt
  python -m scripts.maintenance.ip_order_plan --apply    # 写库（先自己备份 anime.db）
  --db PATH 换库文件。ip_order 只影响往季时间窗，网站每轮开跑时重读，不用重启。
"""
from __future__ import annotations

import collections
import json
import os
import re
import sqlite3
import sys

from backend.db_v2.v2_schema import open_v2
from backend.lib import common
from backend.lib.db import ANIME_DB, DATA_DIR

# 名字看得出的 TV 重编 / 衍生短篇（sequel_label 里的不受影响）
TV_REEDIT = re.compile(r"新编集|新編集|剪辑|編集版|总集|総集|再放送|特别篇|特別編|重制剪")
TV_SHORT = re.compile(r"SHORT!!|休息时间|小剧场|小劇場|迷你|ミニ|mini|ぷち|petit|Petit|Q版|chibi|Chibi|SD|剧场$|学园$|日常$(?<=的日常)|短篇|ちょい")
# 名字/tag 像总集、特别篇的（剧场版、网络用）
RECAP_NAME = re.compile(r"总集|総集|特别篇|特別編|特别版|短篇|短片|小剧场|ミニ|mini|迷你|再编|再編|Recap|剪辑|特典|PV|番外|SP\b|篇章集|精华", re.I)
RECAP_TAGS = {"总集篇", "总集", "剧场总集篇", "特别篇"}
# 名字看不出来、按片名点名的总集篇 / 衍生短篇。只进建议复核，不自行改分类。
RECAP_FILM = {"伤物语-历吸血鬼-"}
RECAP_SUB = (
    "进击的巨人 Season2～觉醒的咆哮～", "进击的巨人 编年史", "航海王 女英雄们的故事", "THE LAST ATTACK",
    "欢迎来到北宇治高中吹奏乐部", "想要传达的旋律", "高达Reconguista in G",
    "It's MyGO!!!!! 前篇", "It's MyGO!!!!! 后篇", "Timeless Medley", "Road to the World",
    "少女乐队的呐喊 青春狂走曲", "TV剪辑版", "窈窕淑女 前篇", "窈窕淑女 后篇",
    "Re：从迷你开始的异世界生活", "迷你刀使",
)
SHORT_WEB = {"历物语"}
LISTS_PATH = os.path.join(DATA_DIR, "ip_order_lists.json")


def load_lists(path: str = LISTS_PATH) -> tuple[dict[int, str], dict[int, str]]:
    """点名表 → (main_force, null)，键是 bgm_id。"""
    with open(path, encoding="utf-8") as f:
        doc = json.load(f)
    return ({int(k): v for k, v in doc.get("main_force", {}).items()},
            {int(k): v for k, v in doc.get("null", {}).items()})


# 名字或集数像短篇、点名表 main_force 里却算正篇的。只进建议复核。
MAIN_FORCE = load_lists()[0] if os.path.exists(LISTS_PATH) else {}
SHORT_TAGS = {"泡面番", "泡面", "短片", "短片集", "小剧场", "Q版"}
WEB_TYPES = ("网络", "WEB")
FILM_TYPES = ("剧场版", "movie")
WEB_MIN_EPS = 6


def is_short(tags: set[str]) -> bool:
    """短篇：有任何短篇 tag 就算（集数分不出来，泡面番也常是 12 集）。"""
    return bool(tags & SHORT_TAGS)


def suggest(rows: list[tuple], sequel_label: dict[int, str]) -> tuple[dict[int, tuple[bool, str]], list[tuple[int, str]]]:
    """启发式：每部番 → (像不像正篇, 理由)；另外返回要人工看的存疑列表。只用来出复核建议。"""
    tags_of = {r[0]: set(json.loads(r[7] or "[]")) for r in rows}
    # 正篇本身就是泡面番的 IP（sequel_label 里有短篇作品）：整个系列都不编号
    short_main_ips = {r[1] for r in rows if r[0] in sequel_label and is_short(tags_of[r[0]])}
    dec: dict[int, tuple[bool, str]] = {}
    unsure: list[tuple[int, str]] = []
    for bid, ip, name, typ, eps, _sd, _old, _tags in rows:
        tg, nm = tags_of[bid], name or ""
        if bid in MAIN_FORCE:
            dec[bid] = (True, "点名正篇：" + MAIN_FORCE[bid])
        elif ip in short_main_ips:
            dec[bid] = (False, "泡面番系列：整个系列不编号")
        elif typ in ("TV", *WEB_TYPES) and is_short(tg):
            dec[bid] = (False, "短篇 tag")
        elif bid in sequel_label:
            dec[bid] = (True, "sequel_label " + str(sequel_label[bid]))
        elif typ == "TV":
            if any(x in nm for x in RECAP_SUB):
                dec[bid] = (False, "TV 剪辑版 / 点名衍生")
            elif TV_REEDIT.search(nm):
                dec[bid] = (False, "TV 重编 / 剪辑 / 总集")
            elif TV_SHORT.search(nm):
                dec[bid] = (False, "TV 衍生短篇（名字）")
            else:
                if RECAP_NAME.search(nm) or (eps and eps <= 4):
                    unsure.append((bid, f"TV 不在 sequel_label，{eps} 集 / 名字像特别篇，仍计入"))
                dec[bid] = (True, "TV")
        elif typ in FILM_TYPES:
            if nm in RECAP_FILM or any(x in nm for x in RECAP_SUB):
                dec[bid] = (False, "点名总集篇")
            elif RECAP_NAME.search(nm) or tg & RECAP_TAGS:
                dec[bid] = (False, "总集 / 特别（名字或 tag）")
            else:
                dec[bid] = (True, "剧场版正篇")
        else:   # 网络 / WEB，不在 sequel_label
            e = eps or 0
            if RECAP_NAME.search(nm) or nm in SHORT_WEB:
                dec[bid] = (False, "番外 / 点名短篇")
            elif e >= WEB_MIN_EPS:
                dec[bid] = (True, f"网络 {e} 集，按 TV")
            elif not e and re.search(r"第.季|\d|[ⅡⅢⅣ]|季", nm):
                dec[bid] = (True, "网络 集数未知，名字是第 N 季")
                unsure.append((bid, "网络 集数未知，按季名计入"))
            else:
                dec[bid] = (False, f"网络 {e} 集 < {WEB_MIN_EPS}")
    return dec, unsure


def number(rows: list[tuple], dec: dict[int, tuple[bool, str]]) -> dict[int, int | None]:
    """每个 IP 按开播日给正篇连续编号 1..n，其余 None。"""
    by_ip: dict[str, list[tuple[str, int]]] = collections.defaultdict(list)
    for r in rows:
        by_ip[r[1]].append((r[5] or "9999", r[0]))
    new: dict[int, int | None] = {}
    for lst in by_ip.values():
        k = 0
        for _sd, bid in sorted(lst):
            if dec[bid][0]:
                k += 1
                new[bid] = k
            else:
                new[bid] = None
    return new


def decide(rows: list[tuple], main_force: dict[int, str], null: dict[int, str]) -> dict[int, tuple[bool, str]]:
    """按点名表分类：main_force 正篇，null 不编号，其余正篇。"""
    dec: dict[int, tuple[bool, str]] = {}
    for r in rows:
        bid = r[0]
        if bid in main_force:
            dec[bid] = (True, "点名正篇：" + main_force[bid])
        elif bid in null:
            dec[bid] = (False, "点名不编号：" + null[bid].split("｜")[-1])
        else:
            dec[bid] = (True, "默认正篇")
    return dec


def plan(conn: sqlite3.Connection) -> tuple[list[tuple], dict, dict, list]:
    """返回 (库里各行, 分类, 新编号, 建议复核)。建议复核 = 启发式和点名表不一致的 + 启发式存疑的。"""
    rows = conn.execute("SELECT bgm_id, ip_id, name_cn, type, episodes, start_date, ip_order, tags FROM anime WHERE bgm_id IS NOT NULL").fetchall()
    sequel_label = {r[0]: r[1] for r in conn.execute("SELECT bgm_id, status FROM anime JOIN sequel_label USING(anime_id) WHERE bgm_id IS NOT NULL")}
    main_force, null = load_lists()
    dec = decide(rows, main_force, null)
    hint, unsure = suggest(rows, sequel_label)
    review = [(b, f"规则建议{'正篇' if hint[b][0] else '不编号'}（{hint[b][1]}），点名表是{'正篇' if dec[b][0] else '不编号'}")
              for b in dec if hint[b][0] != dec[b][0] and b not in main_force]
    review += [(b, why) for b, why in unsure if b not in main_force and b not in null]
    return rows, dec, number(rows, dec), review


def main(argv: list[str]) -> None:
    path = argv[argv.index("--db") + 1] if "--db" in argv else ANIME_DB
    with open_v2(path, readonly=True) as conn:
        rows, dec, new, unsure = plan(conn)
    info = {r[0]: r for r in rows}
    changed = [b for b in new if new[b] != info[b][6]]
    out_dir = os.path.join(common.cache_dir(), "reports")
    os.makedirs(out_dir, exist_ok=True)
    out = os.path.join(out_dir, "ip_order_plan.txt")
    line = lambda b, extra="": f"{info[b][2]} | {info[b][3]} | {info[b][4]}集 | {info[b][5]} | {info[b][6]}→{new[b]} | {dec[b][1]}{extra}"
    with open(out, "w", encoding="utf-8") as f:
        print(f"== 改动 {len(changed)}", file=f)
        for b in sorted(changed, key=lambda b: (info[b][1], info[b][5] or "")):
            print(line(b), file=f)
        print(f"== 建议复核 {len(unsure)}（只是建议，不会自动改；要改就改 data/ip_order_lists.json）", file=f)
        for b, why in unsure:
            print(line(b, "｜" + why), file=f)
    numbered = sum(1 for v in new.values() if v is not None)
    print(f"正篇 {numbered}，NULL {len(new) - numbered}，改动 {len(changed)}，建议复核 {len(unsure)}；明细 {out}")
    if "--apply" in argv:
        with open_v2(path) as conn:
            conn.executemany("UPDATE anime SET ip_order=? WHERE bgm_id=?", [(new[b], b) for b in changed])
        print("已写库", len(changed))


if __name__ == "__main__":
    main(sys.argv[1:])
