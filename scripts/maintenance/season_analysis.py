"""从季榜 JSON 缓存离线重算体检证据，不发布榜单。"""
import json
from collections import defaultdict
from datetime import date
from pathlib import Path

from backend.db_v2.v2_schema import open_v2, season_key
from backend.heat.character import CharacterHeatEngine
from backend.heat.engine import _begin
from backend.heat.models import VideoRecord
from backend.heat.scoring import normalize, score_season_pool
from backend.heat.store import HeatStore
from backend.lib import timeutil
from backend.lib.db import CACHE_DIR

OUT_DIR = Path(CACHE_DIR) / "reports"


def _pools(data):
    """Old caches share one BV record. New ones retain per-work conflicts."""
    videos = {v["bvid"]: VideoRecord(**v) for v in data["videos"]}
    matched = {}
    for aid, keys in data["matched"].items():
        overrides = {v["bvid"]: VideoRecord(**v)
                     for v in data.get("matched_overrides", {}).get(aid, [])}
        matched[int(aid)] = [overrides.get(key, videos[key]) for key in keys]
    begin = data.get("character_begin", 0)
    return [v for v in videos.values() if v.pubdate >= begin], matched


def run_season(label):
    store = HeatStore()
    season = season_key(label)
    path = Path(CACHE_DIR) / f"{season}-seasonal.json"
    if not path.is_file():
        raise FileNotFoundError(f"请先使用 --season {season} --dump-cache --no-publish 导出季榜缓存")
    data = json.loads(path.read_text(encoding="utf8"))
    pool, matched = _pools(data)
    params = dict(half_days=data["half_days"], eval_ts=data["eval_ts"], top_k_videos=len(data["videos"]))
    targets = [t for t in store.load_season_targets(season) if t.is_sensitive or t.anime_id in matched]
    evidence = {}
    anime, baseline = score_season_pool(targets, matched, evidence_by_ip=evidence, **params)
    roster = CharacterHeatEngine(store.db_path).load_season(
        season, known_at=timeutil.from_ts(data["eval_ts"]))
    if data.get("window_basis") == "premiere":
        roster.set_windows({int(k): v for k, v in data["windows"].items()},
                           _begin(date.fromisoformat(season + "-01")), data["eval_ts"])
    males, females = roster.score(
        pool, baseline=baseline, anime_scores={e.anime_id: e.score for e in anime}, **params)
    aliases = defaultdict(list)
    with open_v2(store.db_path, readonly=True) as con:
        for kind, key, term in con.execute("SELECT entity_type, entity_id, term FROM alias WHERE verdict='allow'"):
            aliases[kind, key].append(term)
    # The representative's top BV may come exclusively from a sibling edition.
    texts = {(ip, v.bvid): normalize(" ".join((v.title, *v.tags)))
             for ip, rows in [(None, pool), *evidence.items()] for v in rows}

    def shares(entry):
        key = ("char", str(entry.char_id)) if entry.char_id is not None else ("ip", entry.ip_id)
        ip = None if entry.char_id is not None else entry.ip_id
        return {term: sum(v.contrib_pct for v in entry.top_videos if normalize(term) in texts[ip, v.bvid])
                for term in aliases[key] if term != entry.title}

    return anime, sorted(males + females, key=lambda e: -e.score), shares
