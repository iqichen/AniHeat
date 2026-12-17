"""从季榜 JSON 缓存离线重算体检证据，不发布榜单。"""
import json
from collections import defaultdict
from pathlib import Path

from backend.db_v2.v2_schema import open_v2, season_key
from backend.heat.character import CharacterHeatEngine
from backend.heat.models import VideoRecord
from backend.heat.scoring import normalize, score_season_pool
from backend.heat.store import HeatStore
from backend.lib.db import CACHE_DIR

OUT_DIR = Path(CACHE_DIR) / "reports"


def run_season(label):
    store = HeatStore()
    season = season_key(label)
    path = Path(CACHE_DIR) / f"{season}-seasonal.json"
    if not path.is_file():
        raise FileNotFoundError(f"请先使用 --season {season} --dump-cache --no-publish 导出季榜缓存")
    data = json.loads(path.read_text(encoding="utf8"))
    pool = [VideoRecord(**v) for v in data["videos"]]
    videos = {v.bvid: v for v in pool}
    matched = {int(aid): [videos[key] for key in keys] for aid, keys in data["matched"].items()}
    params = dict(half_days=data["half_days"], eval_ts=data["eval_ts"], top_k_videos=len(pool))
    targets = [t for t in store.load_season_targets(season) if t.is_sensitive or t.anime_id in matched]
    anime, baseline = score_season_pool(targets, matched, **params)
    males, females = CharacterHeatEngine(store.db_path).score_season(
        season, pool, baseline=baseline, **params)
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
