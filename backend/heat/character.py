"""从当季视频池计算角色榜。ScoredEntry 保留归属 anime_id，实体键为 char_id。"""
from __future__ import annotations

import json
from collections import Counter, defaultdict
from dataclasses import dataclass, replace

from backend.db_v2.v2_schema import season_key
from backend.heat_index.percentiles import compute_season_percentiles
from backend.lib import timeutil

from .models import AnimeTarget, ScoredEntry, VideoRecord
from .schema import read_only
from .scoring import SEASONAL_HALF_DAYS, SharedTopFive, compute_dynamic_baseline, normalize, raw_contributions
from .store import HeatStore


SELF_TITLED_COEFFICIENTS: dict[int, float] = {
    11613: 0.60,  # 尼古喵喵
    10682: 0.50,  # 哥布林杀手
    11134: 0.50,  # 哆啦A梦
    21: 0.50,     # 范马刃牙
}


_COLLISION_3PLUS = frozenset("""
孙悟空 诸葛孔明 宫本武藏 秦始皇 波塞冬 哈迪斯 佐佐木 爱丽丝 艾尔莎 维克托 芙蕾雅 迪亚波罗
白细胞 红细胞 血小板 癌细胞 阿童木 杀生丸 犬夜叉 朱丽叶 史蒂芬 塞巴斯蒂安 克拉拉 露易丝 潘多拉
初音未来 小次郎
布鲁克 艾基尔 卡蜜拉 法夫纳 霍金斯 阿斯塔 高木涉 阿尔法 德尔塔 尤贝尔 莱因哈特 菲利斯
卡夫卡 纯爱战士 天气预报 美杜莎 巨噬细胞 t细胞 nk细胞 伏特加 king 理事长 西格玛 18号
""".split())


def _ambiguous(con):
    ips = defaultdict(set)
    for ip, cn, jp in con.execute("SELECT ip_id,name_cn,name_jp FROM character WHERE ip_id IS NOT NULL"):
        for name in (cn, jp):
            key = normalize(name)
            if len(key) >= 3:
                ips[key].add(ip)
    return _COLLISION_3PLUS | {key for key, owners in ips.items() if len(owners) >= 2}


def _terms(row, aliases, blocked, ambiguous):
    denied = {normalize(a["term"]) for a in aliases if a["verdict"] == "deny"}
    names = {normalize(row["name_cn"]): False, normalize(row["name_jp"]): False}
    for a in aliases:
        if a["verdict"] == "allow":
            key = normalize(a["term"])
            names[key] = names.get(key, False) or a["match_mode"] == "bare_ok"
    return {k: bare or (len(k) >= 3 and k not in ambiguous) for k, bare in names.items()
            if k and k not in denied and k not in blocked}


def _strip_super(title: str, supers: tuple[str, ...]) -> str:
    for st in supers:
        title = title.replace(st, " ")
    return title


def _candidates(pool, terms, contexts=None):
    """单字仅查完整标签。其余词只在含首两个字的标题里补查子串；若词是所属番名/IP名的子串，标题匹配前先剔除番名。"""
    tags, prefixes = defaultdict(set), defaultdict(list)
    titles = [normalize(v.title) for v in pool]
    needed = {key[:2] for names in terms.values() for key in names if len(key) > 1}
    for i, v in enumerate(pool):
        for tag in v.tags:
            tags[normalize(tag)].add(i)
        title = titles[i]
        for prefix in {title[j:j + 2] for j in range(len(title) - 1)} & needed:
            prefixes[prefix].append(i)

    candidates = defaultdict(dict)
    for pair, names in terms.items():
        ctx_terms = contexts.get(pair[0], ()) if contexts else ()
        for key, bare in names.items():
            tagged = tags.get(key, set())
            indices = tagged
            if len(key) > 1:
                supers = tuple(sorted((c for c in ctx_terms if len(c) > len(key) and key in c),
                                      key=len, reverse=True))
                if supers:
                    indices = tagged.union(i for i in prefixes.get(key[:2], ())
                                           if i not in tagged and key in _strip_super(titles[i], supers))
                else:
                    indices = tagged.union(i for i in prefixes.get(key[:2], ())
                                           if i not in tagged and key in titles[i])
            for i in indices:
                hits = candidates[i]
                hits[pair] = hits.get(pair, False) or bare
    return candidates


def _rank(entries):
    entries.sort(key=lambda e: (-e.score, e.char_id))
    pct = compute_season_percentiles([e.score for e in entries])
    return [replace(e, rank=i, season_pct=p) for i, (e, p) in enumerate(zip(entries, pct), 1)]


class CharacterHeatEngine:
    def __init__(self, db_path=None):
        self.store = HeatStore(db_path)

    def load_season(self, season):
        season = season_key(season)
        targets = {t.anime_id: t for t in self.store.character_targets(season) if not t.is_sensitive}
        target_ids = json.dumps(list(targets))
        with read_only(self.store.db_path) as con:
            # 同 IP 扩展保留没有出演日期的老角色，排除首演在未来季的角色。
            cast = con.execute("""
                WITH screened AS (SELECT * FROM char_screen WHERE season=?)
                SELECT a.anime_id,c.*,s.screen_score FROM anime a JOIN character c
                  ON (a.ip_order IS NOT NULL AND c.ip_id=a.ip_id AND COALESCE((
                        SELECT min(coalesce(w.season || '-01', date(w.start_date)))
                        FROM appearance p JOIN anime w ON w.anime_id=p.anime_id
                        WHERE p.char_id=c.char_id
                      ), '') < date(? || '-01', '+3 months'))
                     OR EXISTS(SELECT 1 FROM appearance p
                               WHERE p.anime_id=a.anime_id AND p.char_id=c.char_id)
                LEFT JOIN screened s ON s.anime_id=a.anime_id AND s.char_id=c.char_id
                WHERE a.anime_id IN (SELECT value FROM json_each(?)) AND c.status='active'
                  AND COALESCE(s.decision, 'keep') <> 'drop'
                ORDER BY s.decision IN ('keep','manual') DESC,s.screen_score DESC,a.anime_id,c.char_id
            """, (season, season, target_ids))
            people, terms = {}, {}
            for r in cast:
                aid, cid = r["anime_id"], r["char_id"]
                people.setdefault(cid, r)
                terms[aid, cid] = {}
            aliases = defaultdict(list)
            for row in con.execute("""
                SELECT entity_id, term, verdict, match_mode FROM alias
                WHERE entity_type='char' AND entity_id IN (SELECT value FROM json_each(?))
                ORDER BY alias_id
            """, (json.dumps(list(map(str, people))),)):
                aliases[int(row["entity_id"])].append(row)
            ambiguous = _ambiguous(con)
            queries = {}
            for aid, cid in terms:
                t = targets[aid]
                blocked = {normalize(n) for n in (t.title, t.ip_name, t.name_jp)}
                person = people[cid]
                names = _terms(person, aliases[cid], blocked, ambiguous)
                terms[aid, cid] = names
                if aid != person["anime_id"]:
                    continue
                name = person["name_cn"]
                key = normalize(name)
                if len(key) > 1 and names.get(key):
                    queries[cid] = name
                    continue
                bare = next((a["term"] for a in aliases[cid] if a["match_mode"] == "bare_ok"
                             and names.get(normalize(a["term"])) and len(normalize(a["term"])) > 1), None)
                if bare:
                    queries[cid] = bare
                elif key in names:
                    queries[cid] = f"{t.ip_name} {name}"
            side = {r[0] for r in con.execute("""
                SELECT anime_id FROM anime WHERE ip_order IS NULL
                  AND anime_id IN (SELECT value FROM json_each(?))
            """, (target_ids,))}
        return CharacterRoster(targets, people, terms, side, queries)

    def score(self, season: str, pool: list[VideoRecord], *,
              anime_scores: dict[int, float] | None = None, **kwargs):
        return self.load_season(season).score(pool, anime_scores=anime_scores, **kwargs)

    score_season = score


@dataclass
class CharacterRoster:
    targets: dict[int, AnimeTarget]
    people: dict
    terms: dict[tuple[int, int], dict[str, bool]]
    side: set[int]
    queries: dict[int, str]

    def _self_titled_scores(self, anime_scores):
        if not anime_scores:
            return {}
        return {cid: anime_scores[aid] * coeff
                for cid, coeff in SELF_TITLED_COEFFICIENTS.items()
                if cid in self.people and (aid := self.people[cid]["anime_id"]) in anime_scores}

    def search_plan(self, boards, weekly, *, anime_scores: dict[int, float] | None = None):
        derived = self._self_titled_scores(anime_scores)
        limit, extra = (10, 3) if weekly else (20, 5)
        plan = []
        for board, quota in zip(boards, (6, 6) if weekly else (13, 12)):
            eligible = [e for e in board if e.char_id in self.queries and e.char_id not in derived]
            head = [e.char_id for e in eligible if e.score > 0][:quota]
            rest = sorted((e.char_id for e in eligible[len(head):]),
                          key=lambda cid: -(self.people[cid]["screen_score"] or 0))
            for i, cid in enumerate((head + rest)[:limit]):
                term = self.queries[cid]
                plan.append((term, "click", 1))
                if i < extra:
                    plan.append((term, "totalrank", 1) if weekly else (term, "click", 2))
        return plan

    def score(self, pool: list[VideoRecord], *, eval_ts: int | None = None,
              half_days: float = SEASONAL_HALF_DAYS, baseline: dict | None = None,
              top_k_videos: int = 3, drop_zero: bool = False,
              anime_scores: dict[int, float] | None = None) -> tuple[list[ScoredEntry], list[ScoredEntry]]:
        targets, people, terms, side = self.targets, self.people, self.terms, self.side
        derived = self._self_titled_scores(anime_scores)
        if derived:
            terms = {key: names for key, names in terms.items() if key[1] not in derived}
        if eval_ts is None:
            eval_ts = timeutil.ts()
        if baseline is None:
            baseline = compute_dynamic_baseline([v for v in pool if v.pubdate <= eval_ts])
        contexts = {aid: {normalize(k) for k in (*t.search_terms, t.title, t.ip_name, t.name_jp)} - {""}
                    for aid, t in targets.items()}
        # 外传的专有标题优先于同 IP 共用词，避免正篇借共用词命中外传。
        specific = {aid: contexts[aid] - {normalize(targets[aid].ip_name), "剧场版", "电影", "外传"}
                    for aid in side if aid in targets}
        videos = defaultdict(list)
        owners = defaultdict(Counter)
        candidates = _candidates(pool, terms, contexts)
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
            context = explicit | {aid for aid, keys in contexts.items() if aid not in specific and contains(keys)}
            side_ips = {targets[aid].ip_id for aid in explicit}
            hits = set()
            for (aid, cid), standalone in candidates[i].items():
                if context and aid not in context:
                    continue
                if targets[aid].ip_id in side_ips and aid not in explicit:
                    continue
                if standalone or aid in context:
                    hits.add(cid)
                    owners[cid][aid] += 1
            for cid in hits:
                videos[cid].append(v)

        boards = {"M": [], "F": []}
        by_anime = defaultdict(list)
        for cid, r in people.items():
            if r["gender"] not in boards:
                continue
            aid = r["anime_id"]
            if cid in derived:
                score = derived[cid]
                if score > 0 or not drop_zero:
                    boards[r["gender"]].append(ScoredEntry(
                        aid, r["bgm_char_id"], targets[aid].ip_id, r["name_cn"], score, 0, 0.,
                        0, 0, top_videos=(), char_id=cid))
                continue
            raw = raw_contributions(
                videos[cid], baseline, half_days=half_days, eval_ts=eval_ts)
            if drop_zero and raw.total <= 0:
                continue
            leaders = owners[cid].most_common(2)
            if leaders and (len(leaders) == 1 or leaders[0][1] > leaders[1][1]):
                aid = leaders[0][0]
            by_anime[aid].append((cid, raw))

        for aid, cast in by_anime.items():
            budget = SharedTopFive(cast)
            for cid, raw in cast:
                r = people[cid]
                score, top = budget.finalize(raw, top_k_videos)
                boards[r["gender"]].append(ScoredEntry(
                    aid, r["bgm_char_id"], targets[aid].ip_id, r["name_cn"], score, 0, 0.,
                    raw.video_count, raw.up_count, top_videos=top, char_id=cid))
        return _rank(boards["M"]), _rank(boards["F"])
