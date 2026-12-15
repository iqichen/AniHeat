"""从当季视频池计算角色榜。ScoredEntry 保留归属 anime_id，实体键为 char_id。"""
from __future__ import annotations

from collections import defaultdict
from dataclasses import replace
from math import sqrt

from backend.heat_index.percentiles import compute_season_percentiles
from backend.heat_index.schema import season_key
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


def _matches(terms, title, tags, context):
    for key, bare in terms:
        if len(key) == 1:
            if key in tags:
                return True
        elif (context or bare or len(key) > 2) and (key in title or key in tags):
            return True
    return False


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
            people, roster, terms = {}, defaultdict(set), {}
            for r in cast:
                aid, cid = r["anime_id"], r["char_id"]
                if aid not in targets:
                    continue
                people.setdefault(cid, r)
                roster[aid].add(cid)
                t = targets[aid]
                blocked = {normalize(n) for n in (t.title, t.ip_name, t.name_jp)}
                terms[aid, cid] = _terms(r, self.store._aliases(con, "char", cid), blocked)
            side = {r[0] for r in con.execute("""
                SELECT anime_id FROM anime WHERE ip_order IS NULL AND (season=? OR is_ongoing=1)
            """, (season,))}
        return people, roster, terms, side

    def score_season(self, season: str, *, eval_ts: int | None = None,
                     half_days: float = SEASONAL_HALF_DAYS, baseline: dict | None = None,
                     top_k_videos: int = 3) -> tuple[list[ScoredEntry], list[ScoredEntry]]:
        season = season_key(season)
        if eval_ts is None:
            eval_ts = timeutil.ts()
        targets = {t.anime_id: t for t in self.store.character_targets(season)}
        people, roster, terms, side = self._roster(season, targets)
        pool = [v for v in self.store.season_videos(season) if v.pubdate <= eval_ts and v.play > 0]
        if baseline is None:
            baseline = compute_dynamic_baseline(pool)
        contexts = {aid: {normalize(k) for k in (*t.search_terms, t.title, t.ip_name, t.name_jp)} - {""}
                    for aid, t in targets.items()}
        # 外传的专有标题优先于同 IP 共用词，避免正篇借共用词命中外传。
        specific = {aid: contexts[aid] - {normalize(targets[aid].ip_name), "剧场版", "电影", "外传"}
                    for aid in side if aid in targets}
        videos = defaultdict(list)
        for v in pool:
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
            for aid, ids in roster.items():
                if context and aid not in context:
                    continue
                if targets[aid].ip_id in side_ips and aid not in explicit:
                    continue
                for cid in ids:
                    if _matches(terms[aid, cid], title, tags, aid in context):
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
