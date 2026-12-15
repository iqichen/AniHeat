"""Shared v2 SQLite writer and CLI for the three collectors."""
from __future__ import annotations

import argparse
import sys
import time
from collections import defaultdict
from concurrent.futures import ThreadPoolExecutor, as_completed
from pathlib import Path

from backend.db_v2.v2_schema import open_v2
from backend.lib import db, timeutil
from .http_pool import ProxyHttpPool


class Store:
    """Only the calling thread writes to the V2 database."""

    def __init__(self, con):
        self.con = con

    def targets(self, field, scope, limit):
        if field not in ("mal_id", "bgm_id", "anilist_id"):
            raise ValueError(field)
        train = "JOIN sequel_label USING(anime_id)" if scope == "train" else ""
        sql = (f"SELECT a.anime_id, a.{field} FROM anime a {train} "
               f"WHERE a.{field}>0 ORDER BY a.anime_id LIMIT ?")
        targets = defaultdict(list)
        for aid, external in self.con.execute(sql, (limit if limit is not None else -1,)):
            targets[int(external)].append(aid)
        return targets

    def put(self, table, keys, values, *, return_id=None):
        # AniList studios are identified by name, which has no UNIQUE constraint.
        fields = {k: v for k, v in values.items() if v is not None}
        where = " AND ".join(f'"{k}"=?' for k in keys)
        args = tuple(keys.values())
        row = self.con.execute(f"SELECT {return_id or '1'} FROM {table} WHERE {where} LIMIT 1", args).fetchone()
        if row:
            if fields:
                sets = ",".join(f'"{k}"=?' for k in fields)
                self.con.execute(f"UPDATE {table} SET {sets} WHERE {where}", (*fields.values(), *args))
            return row[0]
        record = {**keys, **fields}
        names = ",".join(f'"{k}"' for k in record)
        marks = ",".join("?" for _ in record)
        self.con.execute(f"INSERT INTO {table} ({names}) VALUES ({marks})", tuple(record.values()))
        if return_id:
            return self.con.execute(f"SELECT {return_id} FROM {table} WHERE {where}", args).fetchone()[0]

    def update_anime(self, aid, cover, anilist_id=None):
        if anilist_id is not None:
            self.con.execute(
                "UPDATE anime SET anilist_id=?, cover_url=CASE WHEN trim(coalesce(cover_url,''))='' "
                "THEN coalesce(?,cover_url) ELSE cover_url END WHERE anime_id=?",
                (anilist_id, cover or None, aid))
        elif cover:
            self.con.execute("UPDATE anime SET cover_url=? WHERE anime_id=?", (cover, aid))

    def snapshot(self, table, identity, source, stamp, metrics):
        day = timeutil.parse(stamp).date().isoformat()
        keys = dict(identity, captured_at=stamp)
        if table != "source_snapshot":
            keys["source"] = source
        self.put(table, keys, dict(metrics, quality="observed", batch_id=f"{source}:{day}"))

    def metric(self, aid, source, stamp, **metrics):
        self.snapshot("anime_metric_snapshot", {"anime_id": aid}, source, stamp, metrics)


def parser():
    p = argparse.ArgumentParser()
    p.add_argument("--anime-db", type=Path, default=Path(db.ANIME_DB))
    p.add_argument("--scope", choices=("train", "all"), default="train")
    p.add_argument("--all", dest="scope", action="store_const", const="all")
    p.add_argument("--limit", type=int)
    p.add_argument("--workers", type=int, default=12)
    p.add_argument("--rate-per-node", type=float)
    p.add_argument("--proxy")
    p.add_argument("--no-cache", action="store_true", help="bypass both cache reads and writes")
    return p


def fetch_one(pool, source, base, ids):
    external, = ids

    def valid(data):
        if source == "jikan":
            return isinstance(data.get("data"), dict) and data["data"].get("mal_id") == external
        return data.get("id") == external

    result = pool.request_json(f"{base}/{external}", source=source, key=external, validate=valid)
    return {external: result}


def collect(args, source, field, fetch, write, *, batch=1, rate=1.0):
    start = time.monotonic()
    if args.workers < 1 or (args.limit is not None and args.limit < 0):
        raise ValueError("workers must be positive and limit nonnegative")
    if not args.anime_db.is_file():
        raise FileNotFoundError(args.anime_db)
    speed = args.rate_per_node if args.rate_per_node is not None else rate
    if source == "jikan":
        speed = min(speed, 1.2)
    pool = ProxyHttpPool(speed, args.proxy, no_cache=args.no_cache)
    with open_v2(args.anime_db) as con:
        store = Store(con)
        targets = store.targets(field, args.scope, args.limit)
        ids = sorted(targets)
        total = sum(map(len, targets.values()))
        print(f"[{source}] targets={total} exits={len(pool.nodes)} rate={speed}/s", flush=True)
        done = cached = missing = failed = 0
        with ThreadPoolExecutor(max_workers=args.workers) as executor:
            jobs = {}
            try:
                for i in range(0, len(ids), batch):
                    group = ids[i:i + batch]
                    jobs[executor.submit(fetch, pool, group)] = group
                for job in as_completed(jobs):
                    group = jobs[job]
                    try:
                        results = job.result()
                    except Exception as exc:
                        failed += sum(len(targets[k]) for k in group)
                        print(f"[{source}] {group}: {exc}", file=sys.stderr, flush=True)
                        continue
                    with con:
                        con.execute("BEGIN IMMEDIATE")
                        for k in group:
                            result = results[k]
                            count = len(targets[k])
                            if result.cached:
                                cached += count
                            if not result.data:
                                missing += count
                                continue
                            for aid in targets[k]:
                                write(store, aid, result.data, result.observed_at)
                                done += 1
            finally:
                for job in jobs:
                    job.cancel()
    coverage = done / total if total else 0
    print(f"[{source}] coverage={done}/{total} ({coverage:.1%}) cached={cached} "
          f"missing={missing} failed={failed} elapsed={time.monotonic()-start:.1f}s", flush=True)
    return int(bool(failed))
