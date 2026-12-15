"""Fetch AniList by MAL ID, retaining only SOURCE edges for persistence."""
import hashlib

from . import collect, parser
from .http_pool import Response


QUERY = """
query AniHeat($ids: [Int]) {
  Page(page: 1, perPage: 50) {
    media(type: ANIME, idMal_in: $ids) {
      id idMal popularity favourites coverImage { large }
      studios {
        edges {
          node { id name isAnimationStudio }
        }
      }
      relations {
        edges {
          relationType
          node {
            id type status volumes chapters title { romaji native } siteUrl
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
    title = node.get("title") or {}
    url = node.get("siteUrl")
    status, volumes, chapters = node.get("status"), node.get("volumes"), node.get("chapters")
    work_id = store.put(
        "source_work", {"anilist_id": node["id"]},
        dict(source_type=node.get("type"), status=status, volumes=volumes, chapters=chapters,
             title=title.get("native") or title.get("romaji") or str(node["id"]),
             evidence_url=url, verified_at=stamp), return_id="source_id")
    primary = store.con.execute(
        "SELECT source_id FROM anime_source WHERE anime_id=? AND is_primary=1 LIMIT 1", (aid,)
    ).fetchone()
    keys = {"anime_id": aid, "source_id": work_id}
    store.put("anime_source", keys, dict(is_primary=int(not primary or primary[0] == work_id),
                                         evidence_url=url, verified_at=stamp))
    store.snapshot("source_snapshot", keys, "anilist", stamp,
                   dict(source_status=status, source_volumes=volumes,
                        source_chapters=chapters, evidence_url=url))


def write(store, aid, media, stamp):
    store.update_anime(aid, (media.get("coverImage") or {}).get("large"), media["id"])
    store.metric(aid, "anilist", stamp, anilist_popularity=media.get("popularity"),
                 anilist_favourites=media.get("favourites"))
    for edge in (media.get("relations") or {}).get("edges") or []:
        node = edge.get("node") if edge else None
        if node and edge.get("relationType") in ("SOURCE", "ADAPTATION") and node.get("type") == "MANGA":
            write_source(store, aid, node, stamp)
    for edge in (media.get("studios") or {}).get("edges") or []:
        node = edge.get("node") if edge else None
        if not node or node.get("isAnimationStudio") is True or not node.get("name"):
            continue
        name = str(node["name"]).strip()
        if not name:
            continue
        pid = store.put("producer", {"name": name}, {}, return_id="producer_id")
        store.put("anime_producer", {"anime_id": aid, "producer_id": pid, "role": "producer"},
                  dict(source="anilist", captured_at=stamp))


def run(args):
    return collect(args, "anilist", "mal_id", fetch, write, batch=50, rate=0.5)


if __name__ == "__main__":
    raise SystemExit(run(parser().parse_args()))
