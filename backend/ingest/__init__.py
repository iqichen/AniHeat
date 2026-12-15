"""Shared v2 SQLite writer and CLI for the three collectors."""
from __future__ import annotations

import argparse
import sqlite3
import sys
import time
from collections import defaultdict
from concurrent.futures import ThreadPoolExecutor, as_completed
from contextlib import closing
from pathlib import Path

from backend.lib import db, timeutil
from .http_pool import ProxyHttpPool


class Store:
    """Introspect the installed v2 schema once. Only the calling thread writes."""

    def __init__(self, con):
        self.con = con
        self.tables = {}
        self.anime_id = self.col("anime", "anime_id", "id", "bgm_id")

    def columns(self, table):
        if table not in self.tables:
            schema, _, name = table.rpartition(".")
            rows = self.con.execute(f'PRAGMA {schema or "main"}.table_info("{name}")')
            self.tables[table] = {row[1]: row for row in rows}
            if not self.tables[table]:
                raise ValueError(f"missing v2 table {table}")
        return self.tables[table]

    def col(self, table, *names, required=True):
        columns = self.columns(table)
        for name in names:
            if name in columns:
                return name
        if required:
            raise ValueError(f"{table} requires one of {names}")

    def targets(self, field, scope, limit):
        pk = self.anime_id
        train = ""
        if scope == "train":
            fk = self.col("sequel_label", "anime_id", "base_anime_id", "bgm_id", "mal_id", "id")
            link = fk if fk in ("bgm_id", "mal_id") else pk
            train = f"AND EXISTS (SELECT 1 FROM sequel_label s WHERE s.{fk}=a.{link})"
        sql = (f"SELECT a.{pk}, a.{field} FROM anime a "
               f"WHERE CAST(a.{field} AS INTEGER)>0 {train} ORDER BY a.{pk} LIMIT ?")
        targets = defaultdict(list)
        for aid, external in self.con.execute(sql, (limit if limit is not None else -1,)):
            targets[int(external)].append(aid)
        return targets

    def put(self, table, keys, values, *, return_id=None):
        """Match natural keys even when the installation has no UNIQUE index."""
        columns = self.columns(table)
        if not keys or not keys.keys() <= columns.keys():
            raise ValueError(f"invalid key for {table}: {list(keys)}")
        fields = {k: v for k, v in values.items() if k in columns and k not in keys and v is not None}
        ts = values.get("updated_at") or values.get("captured_at") or values.get("verified_at")
        if ts:
            for tc in ("verified_at", "captured_at"):
                if tc in columns and tc not in keys and tc not in fields:
                    fields[tc] = ts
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
                f"UPDATE anime SET anilist_id=?, cover_url=CASE WHEN trim(coalesce(cover_url,''))='' "
                f"THEN coalesce(?,cover_url) ELSE cover_url END WHERE {self.anime_id}=?",
                (anilist_id, cover or None, aid))
        elif cover:
            self.con.execute(f"UPDATE anime SET cover_url=? WHERE {self.anime_id}=?", (cover, aid))

    def snapshot(self, table, identity, source, stamp, metrics):
        table = "heat." + table
        cols = self.columns(table)
        if not metrics.keys() & cols.keys():
            raise ValueError(f"no matching metric columns in {table}: {list(metrics)}")
        day = timeutil.parse(stamp).date().isoformat()
        dates = {k: day for k in ("snapshot_date", "snap_date", "date", "day", "snapshot_day",
                                  "as_of_date", "as_of", "observed_date", "dt")
                 if k in cols}
        times = {k: stamp for k in ("observed_at", "captured_at", "snapshot_at", "fetched_at",
                                    "collected_at", "recorded_at", "snapshot_ts", "ts", "created_at")
                 if k in cols}
        clock = dates or times
        if not clock:
            raise ValueError(f"missing observation date/time in {table}")
        keys = dict(identity)
        if "source" in cols:
            keys["source"] = source
        elif table.endswith("anime_metric_snapshot"):
            raise ValueError(f"missing source in {table}")
        key = next(iter(clock))
        keys[key] = clock[key]
        if dates and times:
            # Replaying an older cache must not roll back a newer daily sample.
            observed = next(iter(times))
            where = " AND ".join(f'"{k}"=?' for k in keys)
            newer = self.con.execute(f"SELECT 1 FROM {table} WHERE {where} AND {observed}>? LIMIT 1",
                                     (*keys.values(), stamp)).fetchone()
            if newer:
                return
        self.put(table, keys, dict(**metrics, **dates, **times, quality="observed", batch_id=f"{source}:{day}"))

    def metric(self, aid, source, stamp, **metrics):
        columns = self.columns("heat.anime_metric_snapshot")
        if source == "anilist":
            self.col("heat.anime_metric_snapshot", "anilist_popularity", "al_popularity")
            self.col("heat.anime_metric_snapshot", "anilist_favourites", "anilist_favorites",
                     "al_favourites", "al_favorites")
        elif missing := metrics.keys() - columns.keys():
            raise ValueError(f"missing {source} metrics: {sorted(missing)}")
        aid_col = self.col("heat.anime_metric_snapshot", "bgm_id", "anime_id")
        self.snapshot("anime_metric_snapshot", {aid_col: aid}, source, stamp, metrics)


def parser():
    p = argparse.ArgumentParser()
    p.add_argument("--anime-db", type=Path, default=Path(db.DATA_DIR) / "anime_v2.db")
    p.add_argument("--index-db", type=Path, default=Path(db.DATA_DIR) / "heat_index_v2.db")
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
    for path in (args.anime_db, args.index_db):
        if not path.is_file():
            raise FileNotFoundError(path)
    speed = args.rate_per_node if args.rate_per_node is not None else rate
    if source == "jikan":
        speed = min(speed, 1.2)
    pool = ProxyHttpPool(speed, args.proxy, no_cache=args.no_cache)
    with closing(sqlite3.connect(args.anime_db.resolve().as_uri() + "?mode=rw", uri=True, timeout=30)) as con:
        con.execute("PRAGMA foreign_keys=ON")
        con.execute("ATTACH DATABASE ? AS heat", (args.index_db.resolve().as_uri() + "?mode=rw",))
        store = Store(con)
        store.columns("heat.anime_metric_snapshot")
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
