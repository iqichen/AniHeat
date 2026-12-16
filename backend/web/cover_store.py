"""Durable same-origin covers. Run python -m backend.web.cover_store --season YYYY-MM."""
import argparse
import hashlib
import io
import sqlite3
import time
from concurrent.futures import ThreadPoolExecutor
from contextlib import closing
from datetime import datetime, timezone
from pathlib import Path
from threading import BoundedSemaphore, Lock
from urllib.parse import urlsplit

import requests
from PIL import Image

from backend.animedb.bgm_common import API, UA

from .shared import database, repo, season_key

_HOSTS = {"s4.anilist.co", "s3.anilist.co", "lain.bgm.tv", "cdn.myanimelist.net", "api.bgm.tv"}
_LIMIT = 4 * 1024 * 1024
_LOCKS = [Lock() for _ in range(64)]
_SLOTS = BoundedSemaphore(5)
_INIT = Lock()
_SCHEMA = """
CREATE TABLE IF NOT EXISTS cover_asset(
    anime_id INTEGER PRIMARY KEY, content_type TEXT NOT NULL, data BLOB NOT NULL,
    sha256 TEXT NOT NULL, source_url TEXT, width INTEGER, height INTEGER, fetched_at TEXT NOT NULL
);
CREATE TABLE IF NOT EXISTS cover_miss(
    anime_id INTEGER PRIMARY KEY, failed_at INTEGER NOT NULL, reason TEXT
);
"""


def store_path():
    return Path(repo.db_path).with_name("covers.db")


def initialize():
    with _INIT, closing(sqlite3.connect(store_path())) as con:
        con.execute("PRAGMA journal_mode=WAL")
        con.executescript(_SCHEMA)


def _cover_url(value):
    url = (value or "").strip()
    return "" if "no_icon_subject.png" in url.lower() else url


def localize(rows, *, character=False):
    """Resolve a whole API page, including stored covers whose original URL was removed."""
    if character:
        for row in rows:
            cid = row.get("char_id")
            bgm = row.pop("bgm_char_id", None)
            row["cover_url"] = f"/api/cover/character/{cid}" if cid and (
                _cover_url(row.get("cover_url")) or bgm) else None
        return rows
    ids = list({r["anime_id"] for r in rows if r.get("anime_id") and not _cover_url(r.get("cover_url"))})
    stored = set()
    if ids and store_path().exists():
        with database(store_path()) as con:
            for i in range(0, len(ids), 900):
                batch = ids[i:i + 900]
                marks = ",".join("?" for _ in batch)
                stored.update(r[0] for r in con.execute(
                    f"SELECT anime_id FROM cover_asset WHERE anime_id IN ({marks})", batch))
    for row in rows:
        aid = row.get("anime_id")
        row["cover_url"] = f"/api/cover/{aid}" if aid and (
            _cover_url(row.get("cover_url")) or aid in stored) else None
    return rows


def _download(url):
    if "no_icon_subject.png" in url.lower():
        raise ValueError("placeholder")
    parts = urlsplit(url)
    if (parts.scheme != "https" or parts.hostname not in _HOSTS or parts.port not in (443, None)
            or parts.username is not None or "\\" in url):
        raise ValueError("unsupported source")
    deadline = time.monotonic() + 6
    with requests.get(url, stream=True, allow_redirects=False, timeout=(3, 3)) as response:
        if response.status_code != 200 or int(response.headers.get("Content-Length", 0)) > _LIMIT:
            raise ValueError("bad response")
        data = bytearray()
        for chunk in response.iter_content(32768):
            if time.monotonic() > deadline or len(data) + len(chunk) > _LIMIT:
                raise ValueError("image exceeds budget")
            data.extend(chunk)
    with Image.open(io.BytesIO(data), formats=["JPEG", "PNG", "WEBP"]) as img:
        if img.width * img.height > 16000000:
            raise ValueError("oversized image")
        img.load()
        return Image.MIME[img.format], bytes(data), img.width, img.height


def get_asset(aid, *, character=False):
    with database(repo.db_path) as con:
        sql = "SELECT * FROM character WHERE char_id=?" if character else "SELECT cover_url FROM anime WHERE anime_id=?"
        row = con.execute(sql, (aid,)).fetchone()
    if not row:
        return None
    url = _cover_url(dict(row).get("cover_url"))
    bgm = row["bgm_char_id"] if character else None
    if character:
        aid = -aid  # Negative cache keys keep portraits separate from anime with the same ID.
    if not store_path().exists():
        initialize()
    with _LOCKS[aid % len(_LOCKS)], closing(sqlite3.connect(store_path())) as con:
        hit = con.execute("SELECT content_type,data,sha256 FROM cover_asset WHERE anime_id=?", (aid,)).fetchone()
        if hit or not (url or bgm) or con.execute(
            "SELECT 1 FROM cover_miss WHERE anime_id=? AND failed_at>?", (aid, int(time.time()) - 600)
        ).fetchone():
            return hit
        return _store(con, aid, url, bgm)


def _store(con, aid, url, bgm=None):
    try:
        with _SLOTS:
            if not url and bgm:
                # Older databases only have the Bangumi character ID.
                with requests.get(f"{API}/characters/{int(bgm)}", headers={"User-Agent": UA},
                                  timeout=(3, 3), allow_redirects=False) as response:
                    response.raise_for_status()
                    images = response.json().get("images") or {}
                    url = images.get("large") or images.get("medium") or ""
            mime, data, width, height = _download(url)
    except (OSError, ValueError, Image.DecompressionBombError, SyntaxError) as exc:
        with con:
            con.execute("INSERT OR REPLACE INTO cover_miss VALUES (?,?,?)",
                        (aid, int(time.time()), type(exc).__name__))
        return None
    digest = hashlib.sha256(data).hexdigest()
    with con:
        con.execute("INSERT OR REPLACE INTO cover_asset VALUES (?,?,?,?,?,?,?,?)",
                    (aid, mime, data, digest, url, width, height, datetime.now(timezone.utc).isoformat()))
        con.execute("DELETE FROM cover_miss WHERE anime_id=?", (aid,))
    return mime, data, digest


_QUERY = """
query CoverPage($ids: [Int], $page: Int) {
  Page(page: $page, perPage: 50) {
    pageInfo { hasNextPage }
    media(idMal_in: $ids, type: ANIME) {
      idMal popularity coverImage { extraLarge }
    }
  }
}
"""


def _anilist_page(ids, page):
    for attempt in range(4):
        wait = 3 * 2 ** attempt
        try:
            response = requests.post("https://graphql.anilist.co", timeout=(5, 20),
                                     json={"query": _QUERY, "variables": {"ids": ids, "page": page}})
            if response.status_code == 429:
                wait = max(wait, int(response.headers.get("Retry-After", 60)))
            elif response.status_code == 200:
                payload = response.json()
                if not payload.get("errors"):
                    result = payload["data"]["Page"]
                    if isinstance(result["media"], list):
                        return result
            elif response.status_code < 500:
                raise RuntimeError(f"AniList HTTP {response.status_code}")
        except (requests.RequestException, ValueError, KeyError, TypeError):
            pass
        if attempt < 3:
            print(f"AniList 请求暂时失败，{wait} 秒后重试", flush=True)
            time.sleep(wait)
    raise RuntimeError("AniList 请求失败，保留已有封面，请稍后重新同步")


def _anilist_urls(ids):
    urls = {}
    for i in range(0, len(ids), 50):
        batch = ids[i:i + 50]
        page = 1
        best = {}
        while True:
            if i or page > 1:
                time.sleep(2.2)
            result = _anilist_page(batch, page)
            for item in result["media"]:
                mid = item.get("idMal")
                url = (item.get("coverImage") or {}).get("extraLarge")
                if mid not in batch or not url:
                    continue
                popularity = item.get("popularity") or 0
                if mid not in best or popularity > best[mid]:
                    best[mid] = popularity
                    urls[mid] = url
            if not (result.get("pageInfo") or {}).get("hasNextPage"):
                break
            page += 1
        print(f"AniList 查询 {i + len(batch)}/{len(ids)}", flush=True)
    return urls


def _sync_one(row, urls, force):
    aid, mid, old = row
    primary = urls.get(mid)
    url = _cover_url(primary or old)
    hosts = {"s3.anilist.co", "s4.anilist.co"} if primary else {"lain.bgm.tv", "api.bgm.tv"}
    try:
        valid = urlsplit(url).hostname in hosts
    except ValueError:
        valid = False
    with _LOCKS[aid % len(_LOCKS)], closing(sqlite3.connect(store_path())) as con:
        saved = con.execute("SELECT source_url FROM cover_asset WHERE anime_id=?", (aid,)).fetchone()
        if not valid:
            return "retained" if saved else "missing"
        if saved and not primary and urlsplit(saved[0] or "").hostname in {"s3.anilist.co", "s4.anilist.co"}:
            return "retained"
        if force or not saved or saved[0] != url:
            if not _store(con, aid, url):
                return "retained" if saved else "missing"
    return "anilist" if primary else "fallback"


def sync_anilist(season=None, *, force=False):
    from collections import Counter
    from backend.db_v2.v2_schema import open_v2

    initialize()
    with database(repo.db_path) as con:
        rows = [tuple(r) for r in con.execute(
            "SELECT anime_id,mal_id,cover_url FROM anime WHERE (? IS NULL OR season=?) ORDER BY anime_id",
            (season, season))]
    urls = _anilist_urls(sorted({mid for _, mid, _ in rows if mid and mid > 0}))
    stats = Counter()
    # Never hold the business DB writer lock while fetching images.
    with ThreadPoolExecutor(max_workers=4) as pool:
        for start in range(0, len(rows), 50):
            batch = rows[start:start + 50]
            updates = []
            for (aid, mid, old), state in zip(batch, pool.map(lambda r: _sync_one(r, urls, force), batch)):
                stats[state] += 1
                if state == "anilist" and urls[mid] != old:
                    updates.append((urls[mid], aid, mid, old))
            if updates:
                with open_v2(repo.db_path) as con:
                    con.executemany("UPDATE anime SET cover_url=? WHERE anime_id=? AND mal_id=? AND cover_url IS ?",
                                    updates)
            print(f"封面同步 {start + len(batch)}/{len(rows)}", flush=True)
    print(f"AniList 命中 {stats['anilist']} / 兜底命中 {stats['fallback']} / "
          f"缺失 {stats['missing']} / 保留旧图 {stats['retained']}")
    return stats


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    scope = parser.add_mutually_exclusive_group()
    scope.add_argument("--season")
    scope.add_argument("--all", action="store_true")
    parser.add_argument("--sync-anilist", action="store_true")
    parser.add_argument("--force", action="store_true", help="Download matching URLs again")
    parser.add_argument("--top", action="store_true", help="Only the three Top 15 boards")
    args = parser.parse_args()
    if args.sync_anilist:
        if args.top or not (args.all or args.season):
            parser.error("--sync-anilist requires --all or --season YYYY-MM")
        sync_anilist(season_key(args.season) if args.season else None, force=args.force)
        return
    if args.all or args.force:
        parser.error("--all and --force require --sync-anilist")
    if not args.season and not args.top:
        parser.error("provide --season or --top")
    season = season_key(args.season) if args.season else repo.list_seasons()[0]["season"]
    initialize()
    with database(repo.db_path) as con:
        sql = """SELECT DISTINCT e.anime_id FROM ranking_entry e JOIN ranking_run r USING(run_id)
                 WHERE r.season=? AND r.is_current=1 AND r.period_type='seasonal'
                 AND r.status<>'draft' AND e.rank<=15 AND e.anime_id IS NOT NULL""" if args.top else (
            "SELECT anime_id FROM anime WHERE season=?")
        ids = [r[0] for r in con.execute(sql, (season,))]
    with ThreadPoolExecutor(max_workers=4) as pool:
        hits = sum(pool.map(lambda aid: bool(get_asset(aid)), ids))
    print(f"{season}  已固化 {hits}/{len(ids)}  {store_path()}")


if __name__ == "__main__":
    main()
