"""只读核查 settled.json、tuning.json、AniDB 公共资料和 AniHeat 热度榜。

用法：python -m scripts.maintenance.health_check          # 打印问题清单，有 ERROR 时退出码 1
检查项：
  E tuning.json 视频下架/搜索词屏蔽指向不存在的番；ban_pool_groups 指向不存在的 IP
  E bili_heat_overrides.banned 的 bgm_id 不存在
  E 外键错误、热度库引用不存在的实体、无对应榜单条目的视频
  W 同榜重复日文名、缺失外部编号和指标
  W 不同番 / 不同角色之间别名或名字撞车
  W 角色 ip_id 与出场番的 ip_id 不一致；anime 缺 mal_id
  W 空 IP、播出日期倒置、续作日期与证据缺口
"""
from __future__ import annotations

import collections
import json
import sys

from anidb import open_catalog
from backend.db_v2.catalog import bind_catalog
from backend.db_v2.metrics import load_latest_metrics
from backend.lib import timeutil
from backend.lib.db import ANIME_DB, SETTLED_JSON

from backend.lib.manual_lists import bans


def _norm(s: str) -> str:
    return "".join(str(s).split()).lower()


def main() -> int:
    with open_catalog(ANIME_DB, heat=True) as con:
        con.execute("BEGIN")
        bind_catalog(con)
        return _check(con)


def _catalog_warnings(con, today):
    """汇总共享资料中需人工核查的事实。暂缺证据只作提醒。"""
    checks = [
        ("无作品的 IP", "SELECT ip_id FROM ip WHERE NOT EXISTS "
         "(SELECT 1 FROM anime a WHERE a.ip_id=ip.ip_id) ORDER BY ip_id"),
        ("结束早于开播", "SELECT anime_id FROM anime WHERE date(end_date)<date(start_date) ORDER BY anime_id"),
        ("续作缺官宣日或官宣日在未来",
         "SELECT anime_id FROM sequel_label WHERE status IN ('sequel','announced') "
         "AND (date(s2_announce_date) IS NULL OR date(s2_announce_date)>:today) ORDER BY anime_id"),
        ("续作缺证据链接",
         "SELECT anime_id FROM sequel_label WHERE status IN ('sequel','announced') "
         "AND trim(coalesce(evidence_url,''))='' ORDER BY anime_id"),
    ]
    for label, query in checks:
        ids = [str(row[0]) for row in con.execute(query, {"today": today})]
        if ids:
            sample = "、".join(ids[:8]) + ("…" if len(ids) > 8 else "")
            yield f"{label} {len(ids)} 条，ID：{sample}"


def _heat_reference_errors(con):
    """SQLite 无法跨文件约束外键。历史条目检查归属，不要求仍符合今日参榜资格。"""
    if not any(r[1] == "heat" for r in con.execute("PRAGMA database_list")):
        return
    for table, rowid, parent, _ in con.execute("PRAGMA heat.foreign_key_check"):
        yield f"heat.{table} 第 {rowid} 行缺少 {parent} 引用"
    for target, key, tables in (
        ("anime", "anime_id", ("eligible_anime", "char_screen", "ranking_entry")),
        ("character", "char_id", ("eligible_character", "char_screen", "ranking_entry")),
        ("ip", "ip_id", ("ip_heat", "ranking_entry")),
    ):
        for table in tables:
            missing = con.execute(f"""
                SELECT count(*) FROM heat.{table} h
                WHERE h.{key} IS NOT NULL AND NOT EXISTS (
                    SELECT 1 FROM {target} t WHERE t.{key}=h.{key})
            """).fetchone()[0]
            if missing:
                yield f"heat.{table} 有 {missing} 条记录引用不存在的 {key}"


def _check(con):
    with open(SETTLED_JSON, encoding="utf-8-sig") as src:
        doc = json.load(src)
    errs: list[str] = []
    warns: list[str] = []
    E, W = errs.append, warns.append
    warns.extend(_catalog_warnings(con, timeutil.today_str()))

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
    for table, rowid, parent, _ in con.execute("PRAGMA foreign_key_check"):
        E(f"{table} 第 {rowid} 行缺少 {parent} 引用")
    errs.extend(_heat_reference_errors(con))
    orphans = con.execute("""
        SELECT count(*) FROM ranking_top_video v
        LEFT JOIN ranking_entry e USING(run_id, entity_type, entity_id)
        WHERE e.run_id IS NULL
    """).fetchone()[0]
    if orphans:
        E(f"{orphans} 条代表视频缺少榜单条目")
    for season, period, name, ids in con.execute("""
        SELECT r.season, r.period_type, trim(a.name_jp), group_concat(a.anime_id)
        FROM ranking_entry e JOIN ranking_run r USING(run_id) JOIN anime a USING(anime_id)
        WHERE r.is_current=1 AND e.entity_type='anime' AND trim(a.name_jp)<>''
        GROUP BY e.run_id, trim(a.name_jp) HAVING count(*)>1
    """):
        W(f"{season} {period} 同榜日文名重复「{name}」，anime_id={ids}")
    # IP 引用
    for k in bans():
        if k not in bgm_ids:
            E(f"tuning.json 视频下架/搜索词屏蔽 {k} 不在库")
    for g in doc["ban_pool_groups"]["groups"]:
        for e in g:
            if e["ip_id"] not in ips:
                E(f"ban_pool_groups {e['ip_id']}（{e.get('name')}）不在库")
    for k in doc["bili_heat_overrides"]["banned"]:
        if int(k) not in bgm_ids:
            E(f"bili_heat_overrides.banned {k} 不在库")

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
    for field in ("mal_id", "anilist_id"):
        missing = sum(r[field] is None for r in anime.values())
        if missing:
            W(f"{missing} 部作品缺 {field}")

    # MAL 评分/成员数只存在 anime_metric_snapshot
    acols = {r[1] for r in con.execute("PRAGMA main.table_info(anime)")}
    for col in ("mal_score", "mal_members"):
        if col in acols:
            E(f"anime 表不应有 {col}（只维护在 anime_metric_snapshot）")
    gaps = collections.Counter()
    for r in load_latest_metrics(con, include_ip=False):
        item = anime[r["anime_id"]]
        if item["mal_id"] is None:
            continue
        fields = tuple(k for k in ("mal_score", "mal_members") if r[k] is None)
        if fields:
            gaps[fields] += 1
    for fields, count in sorted(gaps.items()):
        W(f"{count} 部作品有 mal_id，缺 {'、'.join(fields)}")

    for t, items in (("ERROR", errs), ("WARN", warns)):
        print(f"== {t} {len(items)}")
        for s in items:
            print("  " + s)
    return 1 if errs else 0


if __name__ == "__main__":
    sys.exit(main())
