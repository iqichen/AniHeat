"""从当季视频池计算角色榜。ScoredEntry 保留归属 anime_id，实体键为 char_id。"""
from __future__ import annotations

import json
from collections import defaultdict
from dataclasses import replace
from math import sqrt

from backend.heat_index.percentiles import compute_season_percentiles
from backend.db_v2.v2_schema import season_key
from backend.lib import timeutil

from .models import ScoredEntry
from .schema import read_only
from .scoring import SEASONAL_HALF_DAYS, compute_dynamic_baseline, normalize, score_videos
from .store import HeatStore


def _terms(row, aliases, blocked):
    denied = {normalize(a["term"]) for a in aliases if a["verdict"] == "deny"}
    names = {normalize(row["name_cn"]): False, normalize(row["name_jp"]): False}
    for a in aliases:
        if a["verdict"] == "allow":
            key = normalize(a["term"])
            names[key] = names.get(key, False) or a["match_mode"] == "bare_ok"
    return [(k, bare) for k, bare in names.items() if k and k not in denied and k not in blocked]


def _candidates(pool, terms):
    """单字仅查完整标签。其余词只在含首两个字的标题里补查子串。"""
    tags, prefixes = defaultdict(set), defaultdict(list)
    titles = [normalize(v.title) for v in pool]
    needed = {key[:2] for names in terms.values() for key, _ in names if len(key) > 1}
    for i, v in enumerate(pool):
        for tag in v.tags:
            tags[normalize(tag)].add(i)
        title = titles[i]
        for prefix in {title[j:j + 2] for j in range(len(title) - 1)} & needed:
            prefixes[prefix].append(i)

    candidates = defaultdict(dict)
    for pair, names in terms.items():
        for key, bare in names:
            tagged = tags.get(key, set())
            indices = tagged
            if len(key) > 1:
                indices = tagged.union(i for i in prefixes.get(key[:2], ())
                                       if i not in tagged and key in titles[i])
            for i in indices:
                # 任一命中词允许裸匹配即可，双字默认仍需作品上下文。
                hits = candidates[i]
                hits[pair] = hits.get(pair, False) or bare or len(key) != 2
    return candidates


def _rank(entries):
    entries.sort(key=lambda e: (-e.score, e.char_id))
    pct = compute_season_percentiles([e.score for e in entries])
    return [replace(e, rank=i, season_pct=p) for i, (e, p) in enumerate(zip(entries, pct), 1)]


class CharacterHeatEngine:
    def __init__(self, db_path=None):
        self.store = HeatStore(db_path)

    def _roster(self, season, targets):
        with read_only(self.store.db_path) as con:
            # 有快照时仅使用入选或人工保留的角色；无快照时可直接使用已维护的出演表。
            cast = con.execute("""
                WITH screened AS (SELECT * FROM char_screen WHERE season=?)
                SELECT a.anime_id,c.*,s.screen_score FROM anime a JOIN character c
                  ON (a.ip_order IS NOT NULL AND c.ip_id=a.ip_id)
                     OR EXISTS(SELECT 1 FROM appearance p
                               WHERE p.anime_id=a.anime_id AND p.char_id=c.char_id)
                LEFT JOIN screened s ON s.anime_id=a.anime_id AND s.char_id=c.char_id
                WHERE (a.season=? OR a.is_ongoing=1) AND c.status='active'
                  AND (NOT EXISTS(SELECT 1 FROM screened)
                       OR c.char_id IN (SELECT char_id FROM screened WHERE decision IN ('keep','manual')))
                ORDER BY s.decision IN ('keep','manual') DESC,s.screen_score DESC,a.anime_id,c.char_id
            """, (season, season))
            people, terms = {}, {}
            for r in cast:
                aid, cid = r["anime_id"], r["char_id"]
                if aid not in targets:
                    continue
                people.setdefault(cid, r)
                terms[aid, cid] = []
            aliases = defaultdict(list)
            for row in con.execute("""
                SELECT entity_id, term, verdict, match_mode FROM alias
                WHERE entity_type='char' AND entity_id IN (SELECT value FROM json_each(?))
                ORDER BY alias_id
            """, (json.dumps(list(map(str, people))),)):
                aliases[int(row["entity_id"])].append(row)
            for aid, cid in terms:
                t = targets[aid]
                blocked = {normalize(n) for n in (t.title, t.ip_name, t.name_jp)}
                terms[aid, cid] = _terms(people[cid], aliases[cid], blocked)
            side = {r[0] for r in con.execute("""
                SELECT anime_id FROM anime WHERE ip_order IS NULL AND (season=? OR is_ongoing=1)
            """, (season,))}
        return people, terms, side

    def score_season(self, season: str, *, eval_ts: int | None = None,
                     half_days: float = SEASONAL_HALF_DAYS, baseline: dict | None = None,
                     top_k_videos: int = 3) -> tuple[list[ScoredEntry], list[ScoredEntry]]:
        season = season_key(season)
        if eval_ts is None:
            eval_ts = timeutil.ts()
        targets = {t.anime_id: t for t in self.store.character_targets(season)}
        people, terms, side = self._roster(season, targets)
        pool = [v for v in self.store.season_videos(season, eval_ts=eval_ts) if v.play > 0]
        if baseline is None:
            baseline = compute_dynamic_baseline(pool)
        contexts = {aid: {normalize(k) for k in (*t.search_terms, t.title, t.ip_name, t.name_jp)} - {""}
                    for aid, t in targets.items()}
        # 外传的专有标题优先于同 IP 共用词，避免正篇借共用词命中外传。
        specific = {aid: contexts[aid] - {normalize(targets[aid].ip_name), "剧场版", "电影", "外传"}
                    for aid in side if aid in targets}
        videos = defaultdict(list)
        candidates = _candidates(pool, terms)
        for i in sorted(candidates):
            v = pool[i]
            title = normalize(v.title)
            tags = {normalize(k) for k in v.tags}

            def contains(keys):
                return any(k in title or k in tags for k in keys)

            explicit = {aid for aid, keys in specific.items() if contains(keys)}
            for aid in specific:
                t = targets[aid]
                if t.ip_name and contains([normalize(t.ip_name)]) and contains(("剧场版", "电影", "映画", "大电影", "外传")):
                    explicit.add(aid)
            context = explicit | {aid for aid, keys in contexts.items() if contains(keys)}
            side_ips = {targets[aid].ip_id for aid in explicit}
            hits = set()
            for (aid, cid), standalone in candidates[i].items():
                if context and aid not in context:
                    continue
                if targets[aid].ip_id in side_ips and aid not in explicit:
                    continue
                if standalone or aid in context:
                    hits.add(cid)
            if hits:
                shared = replace(v, split=1 / sqrt(len(hits)))
                for cid in hits:
                    videos[cid].append(shared)

        boards = {"M": [], "F": []}
        for cid, r in people.items():
            if r["gender"] not in boards:
                continue
            score, count, ups, top = score_videos(videos[cid], baseline, half_days=half_days,
                                                 eval_ts=eval_ts, top_k_videos=top_k_videos)
            aid = r["anime_id"]
            boards[r["gender"]].append(ScoredEntry(
                aid, r["bgm_char_id"], targets[aid].ip_id, r["name_cn"], score, 0, 0.,
                count, ups, top_videos=top, char_id=cid))
        return _rank(boards["M"]), _rank(boards["F"])

    def sync_appearances_from_heat(self, males: list[ScoredEntry], females: list[ScoredEntry], *,
                                   min_ups: int = 5, top_n: int = 30) -> int:
        """用当季 B 站高热角色反哺补录漏挂的 appearance（不覆盖已有记录）。"""
        rows = [
            (e.anime_id, e.char_id, 1, "bili_inferred")
            for board in (males[:top_n], females[:top_n])
            for e in board
            if e.anime_id and e.char_id and e.up_count >= min_ups and e.score > 0
        ]
        if not rows:
            return 0
        from backend.heat.schema import read_write
        with read_write(self.store.db_path) as con:
            before = con.total_changes
            con.executemany(
                "INSERT OR IGNORE INTO appearance(anime_id,char_id,has_cv,bgm_relation) VALUES(?,?,?,?)",
                rows,
            )
            return con.total_changes - before
