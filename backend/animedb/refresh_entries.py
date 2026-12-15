"""刷新已有番剧条目（只改 anime 表已有行，不新增）。
从 Bangumi 拉：评分/人数、开播/完结日、集数、制作公司、标签、中日文名、类型。
默认 dry-run 只打印差异；加 --yes 才写库，写前自动备份到 data/backups/，变更记到 cache/logs/。
热度、角色不在这里处理（热度见 heat_all.py）。

用法：
  python3 backend/animedb/refresh_entries.py --season 2026-10            # 看差异
  python3 backend/animedb/refresh_entries.py --season 2026-07 2026-10 --yes
  python3 backend/animedb/refresh_entries.py --ids 393010 362551 --fields bgm_score bgm_votes --yes
  python3 backend/animedb/refresh_entries.py --all --fields bgm_score bgm_votes --yes   # 全库只刷评分
  python3 backend/animedb/refresh_entries.py --all --dump dump-2026-10-20.zip --yes      # 评分改读 Bangumi Archive 的 dump（zip 或 subject.jsonlines），不联网
  评分借用（如妖精的尾巴 ZERO 用第二季的分）在 data/settled.json 的 bgm_score_from
  开播日人工定（先行配信整季提前放出的番）在 data/settled.json 的 start_date_fixed，刷 start_date 时不用 Bangumi 的
  默认字段不含 name_jp/name_cn/tags（手工校过），需要时 --fields tags 显式刷
  --refetch 忽略缓存重拉；--overwrite-null 允许用空值覆盖（默认 Bangumi 为空就保留库里原值）
"""
from __future__ import annotations

import argparse
import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[2]))
from backend.animedb.bgm_common import Bgm, backup, connect, log_changes, now_iso, parse  # noqa: E402
from backend.lib.manual_lists import settled  # noqa: E402

FIELDS = ["name_jp", "name_cn", "type", "start_date", "end_date", "episodes",
          "studio", "tags", "bgm_score", "bgm_votes"]
# 默认不动中日文名和标签（库里多为手工校过的叫法）；要刷就用 --fields 显式点名
SCORE_FIELDS = ("bgm_score", "bgm_votes")
DEFAULT = ["type", "start_date", "end_date", "episodes", "studio", "bgm_score", "bgm_votes"]


def main():
    ap = argparse.ArgumentParser(description="从 Bangumi 刷新已有番剧条目")
    g = ap.add_mutually_exclusive_group(required=True)
    g.add_argument("--ids", nargs="+", type=int)
    g.add_argument("--season", nargs="+", help="如 2026-10")
    g.add_argument("--all", action="store_true")
    ap.add_argument("--fields", nargs="+", choices=FIELDS, default=DEFAULT)
    ap.add_argument("--yes", action="store_true", help="真正写库（默认 dry-run）")
    ap.add_argument("--refetch", action="store_true")
    ap.add_argument("--overwrite-null", action="store_true")
    ap.add_argument("--dump", help="Bangumi Archive dump（.zip 或 subject.jsonlines）：只刷 bgm_score / bgm_votes，不联网")
    a = ap.parse_args()
    if a.dump:
        a.fields = [f for f in a.fields if f in SCORE_FIELDS] or list(SCORE_FIELDS)

    con = connect()
    if a.ids:
        rows = con.execute(f"select * from anime where bgm_id in ({','.join('?' * len(a.ids))})", a.ids).fetchall()
        missing = set(a.ids) - {r["bgm_id"] for r in rows}
        if missing:
            print(f"库里没有（用 add_entries.py 新增）：{sorted(missing)}")
    elif a.season:
        rows = con.execute(f"select * from anime where season in ({','.join('?' * len(a.season))})", a.season).fetchall()
    else:
        rows = con.execute("select * from anime").fetchall()

    borrow = settled().bgm_score_from   # bgm_id → 借用评分的 bgm_id
    fixed = settled().start_date_fixed  # bgm_id → 人工定的开播日
    bgm = Bgm(refetch=a.refetch)
    dump = load_dump_scores(a.dump, {int(r["bgm_id"]) for r in rows} | set(borrow.values())) if a.dump else None
    changes, log = [], []
    for r in rows:
        bid = int(r["bgm_id"])
        if dump is not None:
            new = dump.get(bid)
            if new is None and bid not in borrow:
                print(f"dump 里没有：{bid} {r['name_cn']}")
                continue
            new = dict(new or {})
        else:
            subj = bgm.subject(bid)
            if not subj:
                print(f"Bangumi 404：{bid} {r['name_cn']}")
                continue
            new = parse(subj, bgm.persons(bid) if "studio" in a.fields else [])
        if bid in borrow:   # 评分借用：分数和人数取来源番的
            src = dump.get(borrow[bid]) if dump is not None else parse(bgm.subject(borrow[bid]) or {}, [])
            for f in SCORE_FIELDS:
                new[f] = (src or {}).get(f)
        if bid in fixed:   # 开播日人工定（settled.json start_date_fixed）
            new["start_date"] = fixed[bid]
        diff = {}
        for f in a.fields:
            nv, ov = new.get(f), r[f]
            if f in SCORE_FIELDS and not nv:   # 评分/人数 0 = 没有数据，永远不写 0
                nv = None
            if nv is None and not a.overwrite_null:
                continue
            if nv != ov:
                diff[f] = (ov, nv)
        if diff:
            changes.append((r["bgm_id"], diff))
            head = f"{r['bgm_id']} {r['name_cn'] or r['name_jp']}"
            print(head)
            log.append(head)
            for f, (ov, nv) in diff.items():
                line = f"    {f}: {ov!r} → {nv!r}"
                print(line)
                log.append(line)

    print(f"\n共 {len(rows)} 部，{len(changes)} 部有变化（网络 {bgm.net} 次，缓存 {bgm.hit} 次）")
    if not changes:
        return
    if not a.yes:
        print("dry-run：没写库。确认后加 --yes。")
        return
    print(f"已备份：{backup('refresh')}")
    stamp = now_iso()
    with con:
        for bid, diff in changes:
            cols = list(diff)
            con.execute(
                f"update anime set {', '.join(c + '=?' for c in cols)}, updated_at=? where bgm_id=?",
                [diff[c][1] for c in cols] + [stamp, bid],
            )
    print(f"已写入 {len(changes)} 部；日志 {log_changes('refresh', log)}")


def load_dump_scores(path: str, ids: set[int]) -> dict[int, dict]:
    """从 dump 读评分：score 为 0 当没有（和接口 parse 一致），人数 = score_details 各档相加。"""
    import io
    import json
    import zipfile

    def lines():
        if path.endswith(".zip"):
            with zipfile.ZipFile(path) as z, z.open("subject.jsonlines") as f:
                yield from io.TextIOWrapper(f, encoding="utf-8")
        else:
            with open(path, encoding="utf-8") as f:
                yield from f

    out = {}
    for line in lines():
        d = json.loads(line)
        if d.get("id") in ids:
            votes = sum((d.get("score_details") or {}).values())
            out[int(d["id"])] = {"bgm_score": d.get("score") or None, "bgm_votes": votes or None}
    return out


if __name__ == "__main__":
    main()
