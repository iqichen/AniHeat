"""全库 B站番剧热度：按 name_heat 逐个 IP 算一次，写进 ip.bili_heat（各季共用）。
时间窗从该 IP 最早开播到现在，不设 120 天上限，不衰减。搜索词、视频系数、同季均分、爆款封顶和季榜同一套计分。
会请求 B站。

- 两次查询之间隔 --gap 秒（默认 0.6）；页与页之间仍走 bili 的限速器（和排行同一套参数）。
- 已有热度且在 --fresh-days 天内的跳过，所以中断后重跑就是断点续跑。
- 8765 后端有排行在跑或排队时先等，不和 /api/rank 同时跑。
- 风控（BILI_API_BLOCKED/空包）：节点池先换节点重试；仍被拦就等 30 秒×次数、间隔加倍再试同一部，同一部第 2 次还拦就记失败跳过；连续 5 部被拦才停（退出码 3）。
- 搜索词：统一用 IP 中文名和别名（ip.name_cn / aliases，不含日文名），和热度榜一样（番剧表不存别名，番名可以很长）。
  为 0 的列进进度文件 zero（要改搜索名就改库里的 IP 名 / 别名）。
- 热度榜按季结果不写进来（榜单当季规则有衰减）。
- settled.json bili_heat_overrides.banned（按 bgm_id 填）要这个 IP 的每一季都在表里才不请求，记 0。还有正常季就照常请求，写入实测。
- 进度写 --progress 指定的 JSON（总数、已完成、预计剩余、为 0 的、失败的）。

  python3 -m backend.animedb.heat_all [--gap 0.6] [--fresh-days 30] [--limit N] [--ids ip_id,...]
"""
from __future__ import annotations

import argparse
import asyncio
import datetime as dt
import json
import sys
import time
import urllib.request
from pathlib import Path

FJSYS = Path(__file__).resolve().parents[2]
sys.path.insert(0, str(FJSYS))

from backend.rank import name_heat  # noqa: E402
from backend.lib import timeutil  # noqa: E402
from backend.animedb import catalog_sync  # noqa: E402
from backend.lib import db
from backend.lib.db import ANIME_DB  # noqa: E402

DB = Path(ANIME_DB)
STATUS_URL = "http://127.0.0.1:8765/api/status"
MAX_BLOCKS = 5     # 连续几部被拦就整体停下
ITEM_BLOCKS = 2    # 同一部被拦几次就跳过它（节点池每次已经换了 3 个节点）


def rank_busy() -> bool:
    try:
        with urllib.request.urlopen(STATUS_URL, timeout=5) as r:
            st = json.loads(r.read().decode("utf-8"))
        return bool(st.get("running")) or bool(st.get("queue"))
    except OSError:
        return False  # 后端没开就不用等


def todo(fresh_days: int) -> list[dict]:
    """要重算的 IP：没热度、过期、或热度是这个 IP 最新一季开播前记的。每行是 catalog_sync.ip_heat_target 加上库存值。"""
    cutoff = timeutil.now() - dt.timedelta(days=fresh_days)
    today = timeutil.today_str()
    rows = db.query(
        """select i.ip_id, i.bili_heat, i.heat_updated_at, max(a.bgm_id) as any_bgm, max(a.start_date) as last_start
           from ip i join anime a on a.ip_id = i.ip_id
           where a.start_date is not null and a.start_date <= ?
           group by i.ip_id order by last_start desc""", (today,), DB)
    out = []
    for r in rows:
        updated = timeutil.parse(r["heat_updated_at"])
        if not (r["bili_heat"] is None or updated is None or updated < cutoff
                or updated.date() < dt.date.fromisoformat(r["last_start"][:10])):
            continue
        target = catalog_sync.ip_heat_target(int(r["any_bgm"]))
        if target:
            out.append(target)
    return out


async def _parallel(rows: list[dict], workers: int, prog: dict, save) -> None:
    """多个 IP 同时算。B站请求都进节点池（优先级 3，详情页和当季榜照样插队），限速按出口 IP。
    同一部被拦两次记失败跳过；连续 MAX_BLOCKS*2 部被拦整体停下。热度榜在跑时全部暂停。"""
    queue = list(rows)
    state = {"streak": 0, "stop": False}

    async def one(r: dict) -> None:
        name = r["ip_name"]
        fixed = catalog_sync.ip_override(r["ip_id"])
        if fixed is not None:
            catalog_sync.record_ip_heat(r["ip_id"], fixed)
            return
        for attempt in range(ITEM_BLOCKS):
            try:
                res = await name_heat._compute(name, name_heat.parse_start(r["first_start"]), r["rep_bgm_id"], r,
                                               priority=name_heat.node_pool.PRIO_OTHER)
            except ValueError as exc:
                prog["failed"].append({"ip_id": r["ip_id"], "name": name, "why": str(exc)})
                return
            except RuntimeError as exc:
                text = str(exc)
                if text.startswith("BILI_API_BLOCKED") and attempt + 1 < ITEM_BLOCKS:
                    await asyncio.sleep(30)
                    continue
                if text.startswith("BILI_API_BLOCKED"):
                    state["streak"] += 1
                    print(f"[跳过] {name}：重试后仍是空包", flush=True)
                    if state["streak"] >= MAX_BLOCKS * 2:
                        state["stop"] = True
                prog["failed"].append({"ip_id": r["ip_id"], "name": name, "why": text[:200]})
                return
            state["streak"] = 0
            catalog_sync.record_ip_heat(r["ip_id"], int(res["heat"]))
            if not res["heat"]:
                prog["zero"].append({"ip_id": r["ip_id"], "name": name, "keyword": res["keyword"]})
            return

    async def worker() -> None:
        while queue and not state["stop"]:
            while await asyncio.to_thread(rank_busy):
                save(status="waiting_rank")
                await asyncio.sleep(30)
            if not queue:
                break
            r = queue.pop(0)
            try:
                await one(r)
            except Exception as exc:   # noqa: BLE001  单部出错不拖垮整批
                prog["failed"].append({"ip_id": r["ip_id"], "name": r["ip_name"], "why": f"{type(exc).__name__}: {exc}"[:200]})
            prog["done"] += 1
            if prog["done"] % 10 == 0 or prog["done"] == len(rows):
                save(status="running")
                print(f"  {prog['done']}/{len(rows)} 约剩 {prog.get('eta_min')} 分钟", flush=True)

    await asyncio.gather(*(worker() for _ in range(workers)))
    if state["stop"]:
        save(status="blocked_stop")
        print("连续多部被拦，整体停下", flush=True)
        raise SystemExit(3)
    save(status="done")
    print(f"完成 {prog['done']}，为 0 的 {len(prog['zero'])}，失败 {len(prog['failed'])}", flush=True)


def main() -> None:
    ap = argparse.ArgumentParser()
    ap.add_argument("--gap", type=float, default=0.6)
    ap.add_argument("--fresh-days", type=int, default=30)
    ap.add_argument("--limit", type=int, default=0)
    ap.add_argument("--ids", default="", help="只跑这些 ip_id（逗号分隔，如 bgm:152567），不管新旧")
    ap.add_argument("--force", action="store_true", help="--ids 时连已存过的也重算")
    ap.add_argument("--workers", type=int, default=1, help="同时算几个 IP（走节点池，按出口 IP 限速；>1 时 --gap 不用）")
    ap.add_argument("--progress", default=str(FJSYS / "cache" / "logs" / "heat_all_progress.json"))
    args = ap.parse_args()
    if args.ids:
        want = {x.strip() for x in args.ids.split(",") if x.strip()}
        # 只跑这些；已在 --fresh-days 内存过的跳过（断点续跑）。--force 时不管新旧
        rows = [r for r in todo(-100000 if args.force else args.fresh_days) if r["ip_id"] in want]
    else:
        rows = todo(args.fresh_days)
    if args.limit:
        rows = rows[: args.limit]
    loop = asyncio.new_event_loop()
    asyncio.set_event_loop(loop)
    gap = args.gap
    prog = {"total": len(rows), "done": 0, "zero": [], "failed": [],
            "started": time.time(), "status": "running"}
    progress = Path(args.progress)
    progress.parent.mkdir(parents=True, exist_ok=True)

    def save(**kw) -> None:
        prog.update(kw)
        el = time.time() - prog["started"]
        left = len(rows) - prog["done"]
        prog["sec_per_anime"] = round(el / prog["done"], 2) if prog["done"] else None
        prog["eta_min"] = round(left * el / prog["done"] / 60, 1) if prog["done"] else None
        prog["updated"] = timeutil.iso()
        progress.write_text(json.dumps(prog, ensure_ascii=False, indent=1), encoding="utf-8")

    print(f"全库热度：待跑 {len(rows)} 部，间隔 {gap}s，并发 {args.workers}", flush=True)
    if args.workers > 1:
        loop.run_until_complete(_parallel(rows, args.workers, prog, save))
        return
    blocks = 0
    item_blocks = 0
    i = 0
    while i < len(rows):
        while rank_busy():
            save(status="waiting_rank")
            time.sleep(30)
        r = rows[i]
        name = r["ip_name"]
        fixed = catalog_sync.ip_override(r["ip_id"])
        if fixed is not None:  # 每一季都封禁：不请求，记 0
            catalog_sync.record_ip_heat(r["ip_id"], fixed)
            i += 1
            prog["done"] += 1
            continue
        try:
            res = name_heat.compute_ip_now(r, loop)
        except ValueError as exc:  # 开播日格式不对、还没开播
            prog["failed"].append({"ip_id": r["ip_id"], "name": name, "why": str(exc)})
            i += 1
            prog["done"] += 1
            continue
        except RuntimeError as exc:
            text = str(exc)
            if text.startswith("BILI_API_BLOCKED"):
                item_blocks += 1
                if item_blocks >= ITEM_BLOCKS:
                    # 同一部换了好几个节点重试都是空包：多半是这个搜索词本身的问题，记失败跳过，不算全局风控
                    print(f"[跳过] {name}：重试 {item_blocks} 次都是空包", flush=True)
                    prog["failed"].append({"ip_id": r["ip_id"], "name": name, "why": "多个节点都返回空包"})
                    item_blocks = 0
                    i += 1
                    prog["done"] += 1
                    continue
                blocks += 1
                print(f"[风控] 第 {blocks} 次：{name}｜{text[:120]}", flush=True)
                if blocks >= MAX_BLOCKS:
                    save(status="blocked_stop", last_error=text[:300])
                    raise SystemExit(3)
                gap = min(gap * 2, 8.0)
                save(status="blocked_backoff", gap=gap)
                time.sleep(30 * blocks)
                continue
            prog["failed"].append({"ip_id": r["ip_id"], "name": name, "why": text[:200]})
            i += 1
            prog["done"] += 1
            time.sleep(gap)
            continue
        blocks = 0
        item_blocks = 0
        catalog_sync.record_ip_heat(r["ip_id"], int(res["heat"]))
        if not res["heat"]:
            prog["zero"].append({"ip_id": r["ip_id"], "name": name, "keyword": res["keyword"]})
        i += 1
        prog["done"] += 1
        if prog["done"] % 10 == 0 or prog["done"] == len(rows):
            save(status="running", gap=gap)
            print(f"  {prog['done']}/{len(rows)} 约剩 {prog.get('eta_min')} 分钟", flush=True)
        time.sleep(gap)
    save(status="done", gap=gap)
    print(f"完成 {prog['done']}，为 0 的 {len(prog['zero'])}，失败 {len(prog['failed'])}", flush=True)


if __name__ == "__main__":
    main()
