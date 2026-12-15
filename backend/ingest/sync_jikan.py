"""Collect MAL organizations and metrics through Jikan."""
from . import collect, fetch_one, parser


def fetch(pool, ids):
    return fetch_one(pool, "jikan", "https://api.jikan.moe/v4/anime", ids)


def write(store, aid, response, stamp):
    anime = response["data"]
    for role in ("producer", "licensor"):
        for item in anime.get(role + "s") or []:
            if not item.get("mal_id"):
                continue
            name = item.get("name")
            url = item.get("url")
            if not name:
                continue
            pid = store.put("producer", {"mal_producer_id": item["mal_id"]},
                            {"name": name}, return_id="producer_id")
            store.put("anime_producer", {"anime_id": aid, "producer_id": pid, "role": role},
                      dict(source="jikan", evidence_url=url, captured_at=stamp))
    store.metric(aid, "jikan", stamp, mal_score=anime.get("score"),
                 mal_members=anime.get("members"))


def run(args):
    return collect(args, "jikan", "mal_id", fetch, write, rate=1.2)


if __name__ == "__main__":
    raise SystemExit(run(parser().parse_args()))
