"""数据体检：settled.json、tuning.json + data/anime.db 交叉检查，只读，不改任何东西。

用法：python -m maint.health_check          # 打印问题清单，有 ERROR 时退出码 1
检查项：
  E tuning.json 视频下架/搜索词屏蔽指向不存在的番；ban_pool_groups 指向不存在的 IP
  E bili_heat_overrides.banned 的 bgm_id 不存在
  E quote_exclude 关键词出现在 quotes.json 台词
  W 不同番 / 不同角色之间别名或名字撞车
  W 角色 ip_id 与出场番的 ip_id 不一致；anime 缺 mal_id
"""
from __future__ import annotations

import collections
import json
import os
import sys

from backend.db_v2.kizashi_queries import load_latest_metrics
from backend.db_v2.v2_schema import open_v2
from backend.lib.db import ANIME_DB, DATA_DIR

QUOTES = os.path.join(DATA_DIR, "quotes.json")


def _norm(s: str) -> str:
    return "".join(str(s).split()).lower()


def main() -> int:
    with open_v2(ANIME_DB, readonly=True) as con:
        return _check(con)


def _check(con):
    from backend.lib.manual_lists import settled, tuning
    doc = settled().doc
    tun = tuning()
    errs: list[str] = []
    warns: list[str] = []
    E, W = errs.append, warns.append

    ips = {r["ip_id"]: r for r in con.execute("SELECT * FROM ip")}
    anime = {r["anime_id"]: r for r in con.execute("SELECT * FROM anime")}
    bgm_ids = {r["bgm_id"] for r in anime.values() if r["bgm_id"] is not None}
    chars = {r["char_id"]: r for r in con.execute("SELECT * FROM character")}
    aliases = collections.defaultdict(list)
    for kind, key, term in con.execute("SELECT entity_type, entity_id, term FROM alias WHERE verdict='allow'"):
        aliases[kind, key].append(term)
    apps = collections.defaultdict(set)
    for cid, aid in con.execute("SELECT char_id, anime_id FROM appearance"):
        apps[cid].add(aid)
    # IP 引用
    for k in tun.ban_anime:
        if k not in bgm_ids:
            E(f"tuning.json 视频下架/搜索词屏蔽 {k} 不在库")
    for g in doc["ban_pool_groups"]["groups"]:
        for e in g:
            if e["ip_id"] not in ips:
                E(f"ban_pool_groups {e['ip_id']}（{e.get('name')}）不在库")
    for k in doc["bili_heat_overrides"]["banned"]:
        if int(k) not in bgm_ids:
            E(f"bili_heat_overrides.banned {k} 不在库")

    # 台词禁入
    if os.path.exists(QUOTES):
        with open(QUOTES, encoding="utf-8-sig") as f:
            rows = json.load(f)
        q = " ".join(row.get(k) or "" for row in rows for k in ("text", "char", "work", "lines")).lower()
        hit = [k for k in doc["quote_exclude"]["keywords"] if k.lower() in q]
        if hit:
            E("quotes.json 台词命中 quote_exclude：" + "、".join(hit))

    # 别名撞车：番（按 IP 去重）
    owner = collections.defaultdict(set)
    for ip_id, r in ips.items():
        for n in [r["name_cn"], *aliases["ip", ip_id]]:
            if n:
                owner[_norm(n)].add(ip_id)
    for n, s in owner.items():
        if len(s) > 1:
            W(f"IP 名/别名撞车「{n}」：" + "、".join(f"{i}({ips[i]['name_cn']})" for i in sorted(s)))
    # 角色：同 IP 之外撞名 / 撞别名（只看会上角色榜的主角、配角）
    hot = {r[0] for r in con.execute(
        "SELECT DISTINCT ap.char_id FROM appearance ap JOIN character ch USING(char_id) "
        "WHERE ap.bgm_relation IN ('主角','配角') AND ch.gender IN ('M','F')")}
    cown = collections.defaultdict(set)
    for cid, r in chars.items():
        if cid not in hot:
            continue
        for n in [r["name_cn"], *aliases["char", str(cid)]]:
            if n and len(_norm(n)) >= 2:
                cown[_norm(n)].add(cid)
    for n, s in cown.items():
        if len({chars[c]["ip_id"] for c in s}) > 1:
            W(f"角色名/别名撞车「{n}」：" + "、".join(f"{chars[c]['name_cn']}@{ips.get(chars[c]['ip_id'], {}) and ips[chars[c]['ip_id']]['name_cn']}" for c in sorted(s)))

    # 角色 IP 一致性
    bad_ip = 0
    for cid, bs in apps.items():
        if cid in chars and chars[cid]["ip_id"] and all(anime.get(b) is not None and anime[b]["ip_id"] != chars[cid]["ip_id"] for b in bs):
            bad_ip += 1
    if bad_ip:
        W(f"{bad_ip} 个角色的 ip_id 和所有出场番都不一致")
    miss = sum(1 for r in anime.values() if r["mal_id"] is None)
    if miss:
        W(f"{miss} 部番缺 mal_id（续作曲线不收）")

    # MAL 评分/成员数只存在 anime_metric_snapshot
    acols = {r[1] for r in con.execute("PRAGMA table_info(anime)")}
    for col in ("mal_score", "mal_members"):
        if col in acols:
            E(f"anime 表不应有 {col}（只维护在 anime_metric_snapshot）")
    nm = sum(1 for r in load_latest_metrics(con) if anime[r["anime_id"]]["mal_id"] is not None
             and (r["mal_score"] is None or r["mal_members"] is None))
    if nm:
        W(f"anime_metric_snapshot 有 {nm} 行有 mal_id 但缺 mal_score/mal_members")

    for t, items in (("ERROR", errs), ("WARN", warns)):
        print(f"== {t} {len(items)}")
        for s in items:
            print("  " + s)
    return 1 if errs else 0


if __name__ == "__main__":
    sys.exit(main())
