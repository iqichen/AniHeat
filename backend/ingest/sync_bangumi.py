"""Collect Bangumi subject statistics and preferred covers."""
from . import collect, fetch_one, parser


def fetch(pool, ids):
    return fetch_one(pool, "bangumi", "https://api.bgm.tv/v0/subjects", ids)


def write(store, aid, subject, stamp):
    images = subject.get("images") or {}
    store.update_anime(aid, images.get("large") or images.get("common"))
    rating = subject.get("rating") or {}
    counts = subject.get("collection") or {}
    store.metric(aid, "bangumi", stamp,
                 bgm_score=rating.get("score"), bgm_votes=rating.get("total"),
                 bgm_wish=counts.get("wish"), bgm_doing=counts.get("doing"),
                 bgm_collect=counts.get("collect"), bgm_on_hold=counts.get("on_hold"),
                 bgm_dropped=counts.get("dropped"))


def run(args):
    return collect(args, "bangumi", "bgm_id", fetch, write)


if __name__ == "__main__":
    raise SystemExit(run(parser().parse_args()))
