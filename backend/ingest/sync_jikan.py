"""Collect MAL organizations and metrics through Jikan."""
from . import collect, fetch_one, parser


def fetch(pool, ids):
    return fetch_one(pool, "jikan", "https://api.jikan.moe/v4/anime", ids)


def write(store, aid, response, stamp):
    anime = response["data"]
    pk = store.col("producer", "producer_id", "id", "mal_id")
    external = store.col("producer", "mal_id", "mal_producer_id", "producer_mal_id", required=False)
    for role in ("producer", "licensor"):
        for item in anime.get(role + "s") or []:
            if not item.get("mal_id"):
                continue
            name = item.get("name")
            url = item.get("url")
            pid = store.put("producer", {external or pk: item["mal_id"]},
                            dict(name=name, name_en=name, url=url, mal_url=url,
                                 site_url=url, updated_at=stamp), return_id=pk)
            aid_col = store.col("anime_producer", "bgm_id", "anime_id")
            store.put("anime_producer", {aid_col: aid, "producer_id": pid, "role": role},
                      dict(source="jikan", evidence_url=url, captured_at=stamp, updated_at=stamp))
    store.metric(aid, "jikan", stamp, mal_score=anime.get("score"),
                 mal_members=anime.get("members"), mal_favorites=anime.get("favorites"))


def run(args):
    return collect(args, "jikan", "mal_id", fetch, write, rate=1.2)


if __name__ == "__main__":
    raise SystemExit(run(parser().parse_args()))
