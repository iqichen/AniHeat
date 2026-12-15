"""按 Bangumi ID 新增番剧条目（anime 表），并挂到 IP 上。
- IP：--ip 指定已有 ip_id；不指定就顺着 Bangumi 前传/续集找库里已有的同系列，找到就挂上；
  都没有就新建 ip（ip_id = bgm:<id>，name_cn 用番名，source_type 可用 --source-type 指定）。
- 季度：--season 指定（如 2026-10）；不指定按开播月自动算（1/4/7/10）。
- 只收 TV / 网络 / 剧场版；OVA 等拒收。已在库里的 ID 跳过（改用 refresh_entries.py）。
- 默认 dry-run 只打印；--yes 才写库，写前自动备份到 data/backups/，日志写 cache/logs/。
- 角色：写库后自动按 Bangumi 只挂主角（chars.import_leads；配角不挂，以后靠嗅探补）。热度不在这里处理。

用法：
  python3 backend/animedb/add_entries.py 512345                         # 预览
  python3 backend/animedb/add_entries.py 512345 512346 --season 2026-10 --yes
  python3 backend/animedb/add_entries.py 512345 --ip bgm:325727 --ip-order 3 --yes
"""
from __future__ import annotations

import argparse
import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[2]))
from backend.animedb.bgm_common import (Bgm, backup, connect, log_changes, now_iso,  # noqa: E402
                                parse, season_of)

ALLOWED = {"TV", "网络", "剧场版"}
SERIES_REL = {"前传", "续集", "主线故事", "全集", "总集篇", "番外篇"}


def find_ip(con, bgm, bid):
    for rel in bgm.related(bid):
        if rel.get("relation") not in SERIES_REL:
            continue
        row = con.execute("select ip_id from anime where bgm_id=?", (rel.get("id"),)).fetchone()
        if row and row["ip_id"]:
            return row["ip_id"], f"沿 {rel['relation']} {rel.get('id')} 找到"
    return None, None


def main():
    ap = argparse.ArgumentParser(description="按 Bangumi ID 新增番剧")
    ap.add_argument("ids", nargs="+", type=int)
    ap.add_argument("--season", help="如 2026-10，不填按开播月算")
    ap.add_argument("--ip", help="挂到已有 ip_id（只能配单个 ID 或同一 IP 的多个）")
    ap.add_argument("--ip-order", type=int, help="正篇第几季")
    ap.add_argument("--source-type", choices=["漫画", "小说", "游戏", "原创"], help="新建 IP 时用")
    ap.add_argument("--yes", action="store_true")
    ap.add_argument("--refetch", action="store_true")
    a = ap.parse_args()

    con = connect()
    if a.ip and not con.execute("select 1 from ip where ip_id=?", (a.ip,)).fetchone():
        sys.exit(f"ip 不存在：{a.ip}")
    bgm = Bgm(refetch=a.refetch)
    plan, log = [], []
    for bid in dict.fromkeys(a.ids):
        if con.execute("select 1 from anime where bgm_id=?", (bid,)).fetchone():
            print(f"已在库：{bid}（刷新请用 refresh_entries.py）")
            continue
        subj = bgm.subject(bid)
        if not subj:
            print(f"Bangumi 404：{bid}")
            continue
        if subj.get("type") != 2:
            print(f"不是动画条目：{bid} {subj.get('name')}")
            continue
        row = parse(subj, bgm.persons(bid))
        if row["type"] not in ALLOWED:
            print(f"类型 {row['type']} 不收：{bid} {row['name_cn'] or row['name_jp']}")
            continue
        row["bgm_id"] = bid
        row["season"] = a.season or season_of(row["start_date"])
        row["ip_order"] = a.ip_order
        new_ip = None
        if a.ip:
            row["ip_id"], why = a.ip, "手动指定"
        else:
            row["ip_id"], why = find_ip(con, bgm, bid)
            if not row["ip_id"]:
                row["ip_id"], why = f"bgm:{bid}", "新建"
                if not con.execute("select 1 from ip where ip_id=?", (row["ip_id"],)).fetchone():
                    new_ip = {"ip_id": row["ip_id"], "name_cn": row["name_cn"] or row["name_jp"],
                              "name_jp": row["name_jp"], "source_type": a.source_type}
        plan.append((row, new_ip))
        line = (f"+ {bid} {row['name_cn'] or row['name_jp']} | {row['type']} | 季 {row['season']} | "
                f"开播 {row['start_date']} | {row['studio']} | "
                f"评分 {row['bgm_score']}({row['bgm_votes']}) | IP {row['ip_id']}（{why}）")
        print(line)
        log.append(line)

    print(f"\n可新增 {len(plan)} 部（网络 {bgm.net} 次，缓存 {bgm.hit} 次）")
    if not plan:
        return
    if not a.yes:
        print("dry-run：没写库。确认后加 --yes。")
        return
    print(f"已备份：{backup('add')}")
    stamp = now_iso()
    with con:
        for row, new_ip in plan:
            if new_ip:
                con.execute("insert into ip(ip_id,name_cn,name_jp,source_type,updated_at) values(?,?,?,?,?)",
                            (new_ip["ip_id"], new_ip["name_cn"], new_ip["name_jp"], new_ip["source_type"], now_iso()))
            row["updated_at"] = stamp
            if not row["name_jp"]:
                row["name_jp"] = row["name_cn"] or str(row["bgm_id"])
            cols = list(row)
            con.execute(f"insert into anime({','.join(cols)}) values({','.join('?' * len(cols))})",
                        [row[c] for c in cols])
    from backend.animedb.chars import import_leads
    with con:
        lines = import_leads(con, [row["bgm_id"] for row, _ in plan])
    print("\n".join(lines))
    print(f"已新增 {len(plan)} 部；日志 {log_changes('add', log + lines)}")
    print("提示：热度未处理，需要时再跑 heat_all。")


if __name__ == "__main__":
    main()
