"""Fetch AniList by MAL ID, retaining only SOURCE edges for persistence."""
import hashlib

from . import collect, parser
from .http_pool import Response


QUERY = """
query AniHeat($ids: [Int]) {
  Page(page: 1, perPage: 50) {
    media(type: ANIME, idMal_in: $ids) {
      id idMal status episodes popularity favourites coverImage { large }
      studios {
        edges {
          isMain
          node { id name isAnimationStudio }
        }
      }
      relations {
        edges {
          relationType
          node {
            id type format status volumes chapters title { romaji native } siteUrl
          }
        }
      }
    }
  }
}
"""


def valid(data):
    if data.get("errors"):
        return False
    try:
        media = data["data"]["Page"]["media"]
        return isinstance(media, list) and all(
            isinstance(m, dict) and m.get("id") and m.get("idMal") for m in media)
    except (KeyError, TypeError):
        return False


def fetch(pool, ids):
    # Per-ID entries survive changes in scope, order and batch boundaries.
    results = {k: pool.lookup("anilist", k) for k in ids}
    pending = [k for k in ids if results[k] is None]
    if pending:
        digest = hashlib.sha256(",".join(map(str, pending)).encode()).hexdigest()
        result = pool.request_json(
            "https://graphql.anilist.co", source="anilist", key="batch_" + digest,
            payload={"query": QUERY, "variables": {"ids": pending}}, validate=valid)
        media = {m["idMal"]: m for m in result.data["data"]["Page"]["media"]}
        for k in pending:
            item = Response(media.get(k, {}), result.observed_at, result.cached)
            pool.save("anilist", k, item)
            results[k] = item
    return results


def write_source(store, aid, node, stamp):
    table = "source_work"
    pk = store.col(table, "source_id", "source_work_id", "id", "work_id", "anilist_id")
    external = store.col(table, "anilist_id", "anilist_media_id", "anilist_source_id", required=False)
    title = node.get("title") or {}
    kind, fmt, status = node.get("type"), node.get("format"), node.get("status")
    url = node.get("siteUrl")
    volumes, chapters = node.get("volumes"), node.get("chapters")
    work_id = store.put(
        table, {external or pk: node["id"]},
        dict(type=kind, media_type=kind, source_type=kind or "UNKNOWN", format=fmt, media_format=fmt,
             status=status, volumes=volumes, chapters=chapters,
             title=title.get("native") or title.get("romaji") or str(node["id"]),
             title_native=title.get("native"), title_romaji=title.get("romaji"),
             evidence_url=url, site_url=url, url=url, anilist_url=url,
             verified_at=stamp, updated_at=stamp), return_id=pk)
    fk = store.col("anime_source", "source_id", "source_work_id", "work_id")
    aid_col = store.col("anime_source", "bgm_id", "anime_id")
    has_primary = store.con.execute(
        f"SELECT {fk} FROM anime_source WHERE {aid_col}=? AND is_primary=1 LIMIT 1", (aid,)
    ).fetchone()
    is_pri = 1 if (not has_primary or has_primary[0] == work_id) else 0
    store.put("anime_source", {aid_col: aid, fk: work_id},
              dict(is_primary=is_pri, relation_type="SOURCE", relation="SOURCE",
                   evidence_url=url, source="anilist", verified_at=stamp, updated_at=stamp))
    snap_fk = store.col("heat.source_snapshot", "source_id", "source_work_id", "work_id", "anilist_id")
    snap_aid = store.col("heat.source_snapshot", "bgm_id", "anime_id", required=False)
    snap_key = {snap_fk: node["id"] if snap_fk == "anilist_id" else work_id}
    if snap_aid:
        snap_key[snap_aid] = aid
    store.snapshot("source_snapshot", snap_key,
                   "anilist", stamp, dict(status=status, volumes=volumes, chapters=chapters,
                                          source_status=status, source_volumes=volumes,
                                          source_chapters=chapters, evidence_url=url, format=fmt))


def write(store, aid, media, stamp):
    store.update_anime(aid, (media.get("coverImage") or {}).get("large"), media["id"])
    popularity, favourites = media.get("popularity"), media.get("favourites")
    store.metric(aid, "anilist", stamp,
                 anilist_popularity=popularity, anilist_favourites=favourites,
                 anilist_favorites=favourites, anilist_status=media.get("status"),
                 anilist_episodes=media.get("episodes"), al_popularity=popularity,
                 al_favourites=favourites, al_favorites=favourites,
                 al_status=media.get("status"), al_episodes=media.get("episodes"))
    for edge in (media.get("relations") or {}).get("edges") or []:
        node = edge.get("node") if edge else None
        if node and edge.get("relationType") in ("SOURCE", "ADAPTATION") and node.get("type") == "MANGA":
            write_source(store, aid, node, stamp)
    pk = store.col("producer", "producer_id", "id")
    aid_col = store.col("anime_producer", "bgm_id", "anime_id")
    for edge in (media.get("studios") or {}).get("edges") or []:
        node = edge.get("node") if edge else None
        if not node or node.get("isAnimationStudio") is True or not node.get("name"):
            continue
        name = str(node["name"]).strip()
        if not name:
            continue
        pid = store.put("producer", {"name": name}, dict(updated_at=stamp), return_id=pk)
        store.put("anime_producer", {aid_col: aid, "producer_id": pid, "role": "producer"},
                  dict(source="anilist", captured_at=stamp, updated_at=stamp))


def run(args):
    return collect(args, "anilist", "mal_id", fetch, write, batch=50, rate=0.5)


if __name__ == "__main__":
    raise SystemExit(run(parser().parse_args()))
