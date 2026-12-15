"""从单库视频池离线重算体检证据，不发布榜单。"""
from collections import defaultdict
from dataclasses import replace
from pathlib import Path

from backend.db_v2.v2_schema import open_v2
from backend.heat.character import CharacterHeatEngine
from backend.heat.scoring import SEASONAL_HALF_DAYS, compute_video_relevance, normalize, score_season_pool
from backend.heat.store import HeatStore
from backend.lib import timeutil
from backend.lib.db import CACHE_DIR

OUT_DIR = Path(CACHE_DIR) / "maint"


def run_season(label):
    store = HeatStore()
    now = timeutil.ts()
    targets = store.load_season_targets(label)
    pool = store.season_videos(label, eval_ts=now)
    groups = [list(t.search_terms) for t in targets]
    matched = defaultdict(list)
    for v in pool:
        raw = {"title": v.title, "tags": v.tags}
        for t in targets:
            coef, split = compute_video_relevance(raw, t, groups)
            if coef:
                matched[t.anime_id].append(replace(v, coef=coef, split=split))
    anime, _ = score_season_pool(targets, matched, half_days=SEASONAL_HALF_DAYS,
                                 eval_ts=now, top_k_videos=len(pool))
    males, females = CharacterHeatEngine(store.db_path).score_season(
        label, eval_ts=now, top_k_videos=len(pool))
    aliases = defaultdict(list)
    with open_v2(store.db_path, readonly=True) as con:
        for kind, key, term in con.execute("SELECT entity_type, entity_id, term FROM alias WHERE verdict='allow'"):
            aliases[kind, key].append(term)
    texts = {v.bvid: normalize(" ".join((v.title, *v.tags))) for v in pool}

    def shares(entry):
        key = ("char", str(entry.char_id)) if entry.char_id is not None else ("ip", entry.ip_id)
        return {term: sum(v.contrib_pct for v in entry.top_videos if normalize(term) in texts[v.bvid])
                for term in aliases[key] if term != entry.title}

    return anime, sorted(males + females, key=lambda e: -e.score), shares
