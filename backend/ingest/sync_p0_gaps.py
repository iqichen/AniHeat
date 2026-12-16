"""P0 (20261216). Run python -m backend.ingest.sync_p0_gaps --apply.

Without --apply, only fetch and cache responses. Never infer labels or dates.
"""
from __future__ import annotations

import argparse
import hashlib
import json
import os
from http.client import HTTPException
from pathlib import Path
from urllib.parse import quote, urlencode

from backend.db_v2.kizashi_queries import load_kizashi_training_rows
from backend.db_v2.v2_schema import open_v2
from backend.lib import db, timeutil
from . import ProxyHttpPool, Store, sync_anilist, sync_jikan

REPORTS = Path(db.CACHE_DIR) / "reports"
QUEUE = REPORTS / "p0_audit_queues_20261216.json"
PROXY = "http://127.0.0.1:7897"
REASON = "non_jp_commission_adult_swim"
FIELDS = ("mal_score", "mal_members", "anilist_popularity", "anilist_favourites", "pixiv_illusts")
QUERY = """
query P0($ids: [Int]) {
  Page(page: 1, perPage: 50) {
    media(type: ANIME, id_in: $ids) {
      id idMal popularity favourites
      studios { edges { node { name isAnimationStudio } } }
      relations { edges {
        relationType
        node { id type format status volumes chapters title { romaji native } siteUrl }
      } }
    }
  }
}
"""


def check(con):
    if con.execute("PRAGMA integrity_check").fetchone()[0] != "ok" or con.execute(
            "PRAGMA foreign_key_check").fetchone():
        raise ValueError("SQLite integrity or foreign key check failed")


def backup(con, folder):
    result = tuple(con.execute("PRAGMA wal_checkpoint(TRUNCATE)").fetchone())
    if result != (0, 0, 0):
        raise RuntimeError(f"WAL checkpoint failed: {result}")
    folder.mkdir(parents=True, exist_ok=True)
    dest = folder / "anime_v2_pre_p0_20261216.db"
    if dest.exists():
        dest = dest.with_stem(dest.stem + "_" + timeutil.now().strftime("%Y%m%d_%H%M%S_%f"))
    dest.touch(exist_ok=False)
    with open_v2(dest) as target:
        con.backup(target)
        check(target)
    print(f"checkpoint={result} backup={dest}", flush=True)
    return dest


def validate(con, rows):
    if not db.is_v2(con) or not con.execute(
            "SELECT 1 FROM anime WHERE anime_id=1862 AND mal_id=56285").fetchone():
        raise ValueError("Wrong database or Ninja Kamui ID")
    for aid, row in rows.items():
        item = con.execute("SELECT mal_id,anilist_id,ip_id,in_kizashi FROM anime WHERE anime_id=?",
                           (aid,)).fetchone()
        if (not item or item[:2] != (row["mal_id"], row["anilist_id"]) or not item[3]
                or ("ip_id" in row and row["ip_id"] != item[2])):
            raise ValueError(f"Queue/database mismatch: {aid}")


def exclude(con):
    return con.execute("""
        UPDATE anime SET in_kizashi=0, exclude_reason=?
        WHERE anime_id=1862 AND mal_id=56285 AND (in_kizashi<>0 OR exclude_reason IS NOT ?)
    """, (REASON, REASON)).rowcount


def pixiv(pool, tag):
    params = urlencode(dict(word=tag, s_mode="s_tag_full", type="illust_and_ugoira", p=1))
    url = f"https://www.pixiv.net/ajax/search/illustrations/{quote(tag, safe='')}?{params}"

    def valid(data):
        body = data.get("body")
        if not isinstance(body, dict) or not isinstance(body.get("illust"), dict):
            return False
        group = body["illust"]
        return (data.get("error") is False and type(group.get("total")) is int
                and group["total"] >= 0 and isinstance(group.get("data"), list)
                and bool(group["data"]) == bool(group["total"]))

    return pool.request_json(url, source="pixiv", key=hashlib.sha256(params.encode()).hexdigest(),
                             validate=valid)


def fetch(q1, rows, tags, cache):
    def pool(rate):
        return ProxyHttpPool(rate, cache_dir=cache, retries=2)

    results = {"anilist": {}, "jikan": {}, "pixiv": {}}
    errors = []

    def run(source, jobs, request):
        for key in jobs:
            try:
                results[source].update(request(key))
            except (OSError, HTTPException, ValueError) as exc:
                errors.append([source, key, str(exc)])
                print(source, key, exc, flush=True)
                if (isinstance(getattr(exc, "reason", exc), ConnectionRefusedError)
                        or getattr(exc, "code", None) in (401, 403, 429)):
                    break

    ani = pool(0.4)

    def batch(ids):
        digest = hashlib.sha256((QUERY + str(ids)).encode()).hexdigest()
        result = ani.request_json("https://graphql.anilist.co", source="anilist", key=digest,
                                  payload={"query": QUERY, "variables": {"ids": ids}},
                                  validate=sync_anilist.valid)
        media = {m["id"]: m for m in result.data["data"]["Page"]["media"]}
        found = {}
        for aid, row in rows.items():
            if row["anilist_id"] in ids:
                m = media.get(row["anilist_id"])
                if m and m["idMal"] == row["mal_id"]:
                    found[aid] = (m, result.observed_at)
                else:
                    errors.append(["anilist", aid, "missing or conflicting external ID"])
        return found

    ids = sorted({r["anilist_id"] for r in rows.values()})
    run("anilist", [ids[i:i+25] for i in range(0, len(ids), 25)], batch)
    mal = pool(0.8)
    run("jikan", sorted({r["mal_id"] for r in q1.values()}), lambda mid: sync_jikan.fetch(mal, [mid]))
    px = pool(0.4)
    run("pixiv", sorted(set(tags.values()) - {None, ""}), lambda tag: {tag: pixiv(px, tag)})
    return results, errors


def credit(store, aid, name, stamp, *, mid=None, role="producer", url=None):
    if not name or not name.strip():
        return
    name = name.strip()
    con = store.con
    item = con.execute("SELECT producer_id FROM producer WHERE mal_producer_id=?", (mid,)).fetchone()
    if item:
        pid = item[0]
    else:
        matches = con.execute("SELECT producer_id,mal_producer_id FROM producer WHERE name=?",
                              (name,)).fetchall()
        if not matches:
            pid = store.put("producer", {"name": name}, {"mal_producer_id": mid}, return_id="producer_id")
        elif len(matches) == 1 and (not mid or matches[0][1] is None):
            pid = matches[0][0]
            if mid:
                con.execute("UPDATE producer SET mal_producer_id=? WHERE producer_id=?", (mid, pid))
        else:
            return
    con.execute("""INSERT INTO anime_producer(anime_id,producer_id,role,source,evidence_url,captured_at)
                   VALUES(?,?,?,?,?,?) ON CONFLICT(anime_id,producer_id,role) DO NOTHING""",
                (aid, pid, role, "jikan" if mid else "anilist", url, stamp))


def metrics(store, aid, row, tag, results):
    item = results["jikan"].get(row["mal_id"])
    if item:
        m, stamp = item.data["data"], item.observed_at
        if m.get("members") is not None or m.get("score") is not None:
            store.metric(aid, "jikan", stamp, mal_score=m.get("score"), mal_members=m.get("members"))
        for role in ("producer", "licensor"):
            for p in m.get(role + "s") or []:
                if p.get("mal_id"):
                    credit(store, aid, p.get("name"), stamp, mid=p["mal_id"], role=role, url=p.get("url"))
    if aid in results["anilist"]:
        m, stamp = results["anilist"][aid]
        if m.get("popularity") is not None or m.get("favourites") is not None:
            store.metric(aid, "anilist", stamp, anilist_popularity=m.get("popularity"),
                         anilist_favourites=m.get("favourites"))
        for edge in (m.get("studios") or {}).get("edges") or []:
            node = edge.get("node") or {}
            if node.get("isAnimationStudio") is False:
                credit(store, aid, node.get("name"), stamp)
    item = results["pixiv"].get(tag)
    if item:
        store.snapshot("ip_metric_snapshot", {"ip_id": row["ip_id"]}, "pixiv", item.observed_at,
                       dict(pixiv_illusts=item.data["body"]["illust"]["total"], pixiv_query=tag))


def source(store, aid, row, media, stamp):
    # ADAPTATION can also point to a spin-off of an original or game.
    formats = {"漫画": {"MANGA", "ONE_SHOT"}, "小说": {"NOVEL"}}.get(row["src"], set())
    candidates = {}
    for edge in (media.get("relations") or {}).get("edges") or []:
        n = edge.get("node") or {}
        if (edge.get("relationType") in ("SOURCE", "ADAPTATION") and n.get("type") == "MANGA"
                and n.get("id") and n.get("format") in formats):
            candidates[n["id"]] = n
    if not candidates:
        return
    con = store.con
    linked = con.execute("""SELECT w.* FROM anime_source s JOIN source_work w USING(source_id)
                            WHERE s.anime_id=? ORDER BY s.is_primary DESC,s.source_id LIMIT 1""",
                         (aid,)).fetchone()
    if linked and linked["anilist_id"]:
        node = candidates.get(linked["anilist_id"])
    else:
        node = next(iter(candidates.values())) if len(candidates) == 1 else None
    if not node:
        return
    title = node.get("title") or {}
    name = title.get("native") or title.get("romaji")
    if not name:
        return
    work = con.execute("SELECT * FROM source_work WHERE anilist_id=?", (node["id"],)).fetchone()
    if linked and not linked["anilist_id"]:
        # Preserve manual volume counts and adapted_* fields on existing local works.
        if (work or linked["title"] not in title.values() or con.execute(
                "SELECT 1 FROM anime_source WHERE source_id=? AND anime_id<>?",
                (linked["source_id"], aid)).fetchone()):
            return
        work = linked
    url = node.get("siteUrl")
    vol = node.get("volumes")
    if type(vol) is not int or vol < 1:
        vol = None
    fields = dict(anilist_id=node["id"], title=name, source_type=node["type"], status=node.get("status"),
                  volumes=vol, chapters=node.get("chapters"), evidence_url=url)
    if work:
        sid = work["source_id"]
        changes = {k: v for k, v in fields.items() if work[k] is None and v is not None}
        if changes:
            store.put("source_work", {"source_id": sid}, dict(changes, verified_at=stamp))
    else:
        sid = store.put("source_work", {"anilist_id": fields.pop("anilist_id")},
                        dict(fields, verified_at=stamp), return_id="source_id")
    keys = dict(anime_id=aid, source_id=sid)
    if not linked:
        store.put("anime_source", keys, dict(is_primary=1, evidence_url=url, verified_at=stamp))
    elif not linked["anilist_id"]:
        con.execute("""UPDATE anime_source SET evidence_url=coalesce(evidence_url,?), verified_at=?
                       WHERE anime_id=? AND source_id=?""", (url, stamp, aid, sid))
    if vol and (not work or work["volumes"] is None or not linked):
        if work and work["volumes"] not in (None, vol):
            return
        store.snapshot("source_snapshot", keys, "anilist", stamp,
                       dict(source_status=node.get("status"), source_volumes=vol,
                            source_chapters=node.get("chapters"), evidence_url=url))


def state(con, q1, q3):
    rows = {r["anime_id"]: r for r in load_kizashi_training_rows(con, cohort=True)}
    missing = {k: [aid for aid in q1 if rows[aid][k] is None] for k in FIELDS}
    missing["source_volumes"] = [aid for aid in q3 if rows[aid]["work_volumes"] is None]
    return missing


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--apply", action="store_true")
    args = parser.parse_args()
    queue = json.loads(QUEUE.read_text(encoding="utf-8"))
    q1, q3 = ({r["anime_id"]: r for r in queue[key]} for key in ("q1_gaps", "q3_vols"))
    rows = {**q3, **q1}
    if (len(q1), len(q3), len(rows)) != (33, 109, 141):
        raise ValueError("Unexpected queue size")
    path = Path(db.ANIME_DB)
    cache = Path(db.CACHE_DIR) / "ingest" / "p0" / timeutil.today_str()
    tags = {aid: r["name_jp"] for aid, r in q1.items()}
    if not args.apply:
        results, errors = fetch(q1, rows, tags, cache)
        print({k: len(v) for k, v in results.items()}, errors)
        return int(bool(errors))
    if not path.is_file():
        raise FileNotFoundError(path)
    with open_v2(path) as con:
        validate(con, rows)
        dest = backup(con, path.parent / "backups")
        con.execute("BEGIN IMMEDIATE")
        validate(con, rows)
        changed = exclude(con)
        check(con)
        con.commit()
        print(f"1862 excluded, changed={changed}", flush=True)
        for aid, row in q1.items():
            ip = con.execute("SELECT pixiv_query,name_jp FROM ip WHERE ip_id=?", (row["ip_id"],)).fetchone()
            tags[aid] = ip[0] or ip[1] or tags[aid]
        results, errors = fetch(q1, rows, tags, cache)
        con.execute("BEGIN IMMEDIATE")
        validate(con, rows)
        before = state(con, q1, q3)
        store = Store(con)
        for aid, row in q1.items():
            metrics(store, aid, row, tags[aid], results)
        for aid, (media, stamp) in results["anilist"].items():
            source(store, aid, rows[aid], media, stamp)
        check(con)
        after = state(con, q1, q3)
        if any(set(after[k]) - set(before[k]) for k in after):
            raise ValueError("Coverage regressed")
        ninja = dict(con.execute("SELECT anime_id,in_kizashi,exclude_reason FROM anime WHERE anime_id=1862").fetchone())
        if ninja["in_kizashi"] or ninja["exclude_reason"] != REASON:
            raise ValueError("Exclusion not persisted")
        con.commit()
    report = dict(backup=str(dest), ninja=ninja, errors=errors, missing=after,
                  fetched={k: len(v) for k, v in results.items()},
                  filled={k: sorted(set(before[k]) - set(after[k])) for k in after})
    target = REPORTS / f"p0_sync_{timeutil.stamp()}.json"
    target.write_text(json.dumps(report, ensure_ascii=False, indent=2), encoding="utf-8")
    print(target, {k: len(v) for k, v in report["filled"].items()}, flush=True)
    return int(bool(errors))


if __name__ == "__main__":
    raise SystemExit(main())
