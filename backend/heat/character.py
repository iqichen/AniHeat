"""从当季视频池计算角色榜。ScoredEntry 保留归属 anime_id，实体键为 char_id。"""
from __future__ import annotations

import json
import re
import unicodedata
from collections import Counter, defaultdict
from dataclasses import dataclass, field, replace
from functools import cached_property, lru_cache
from itertools import islice

from backend.db_v2.v2_schema import season_key
from backend.heat_index.percentiles import compute_season_percentiles
from backend.lib import timeutil

from .models import AnimeTarget, ScoredEntry, VideoRecord
from .schema import ranking_inputs
from .scoring import (SEASONAL_HALF_DAYS, SharedTopFive, compute_dynamic_baseline, normalize,
                      raw_contributions, unique_videos)
from .store import HeatStore


# 只合并榜位。资料、出场记录和各自的搜索词仍使用原始 char_id。
RANKING_IDENTITIES = {
    7592: 7588,  # 工藤新一 → 江户川柯南
    9646: 7604,  # 冲矢昴 → 赤井秀一
}


SELF_TITLED_COEFFICIENTS: dict[int, float] = {
    11613: 0.60,  # 尼古喵喵
    10682: 0.50,  # 哥布林杀手
    11134: 0.50,  # 哆啦A梦
    21: 0.50,     # 范马刃牙
}


_COLLISION_3PLUS = frozenset("""
孙悟空 诸葛孔明 宫本武藏 秦始皇 波塞冬 哈迪斯 佐佐木 爱丽丝 艾尔莎 维克托 芙蕾雅 迪亚波罗
白细胞 红细胞 血小板 癌细胞 阿童木 杀生丸 犬夜叉 朱丽叶 史蒂芬 塞巴斯蒂安 克拉拉 露易丝 潘多拉
初音未来 初音ミク 小次郎 基尔伯特
布鲁克 艾基尔 卡蜜拉 法夫纳 霍金斯 阿斯塔 高木涉 阿尔法 德尔塔 尤贝尔 莱因哈特 菲利斯
卡夫卡 纯爱战士 天气预报 美杜莎 巨噬细胞 t细胞 nk细胞 伏特加 king 理事长 西格玛 18号
""".split())

# 同名异作误配只排除具体角色和投稿的组合。保留其他角色、作品和联动。
_UNRELATED_CHARACTER_VIDEOS = frozenset({
    (7607, "BV1Ms411e7Hz"),  # 《人间失格》书评中的作者太宰治
    (8736, "BV1Kp411d7Xq"),  # 兰斯洛特机甲开箱，只在片名中出现鲁路修
    (8987, "BV1SJ411w7SY"),  # 票房对比仅提到电影片名《哪吒》
    (7614, "BV1JyeJ6CEw5"),  # 文炼的泉镜花，非文豪野犬
    (8307, "BV1M541187cu"),  # 宝可梦的嘉德丽雅，非紫罗兰永恒花园
    (10713, "BV1vGx4zJEJY"),  # 片名《琉璃的宝石》，非石纪元的琉璃
})

# 同一投稿仍可单独点名短名角色。完整标签按原规则判断。
_TITLE_HOMONYMS = {
    (18578, "芙兰"): ("芙兰达", "芙兰姆"),
    (11761, "赫萝"): ("赫萝老师",),
    (8041, "圆谷光彦"): ("圆谷光彦的姐姐圆谷朝美",),
    (9237, "初音"): ("初音未来", "初音ミク"),
    (10767, "修罗"): ("异修罗",),
    (8552, "t细胞"): ("调节t细胞", "调节性t细胞"),
    (9426, "真人"): ("真人大小", "真人版咒术回战", "ai生成真人第三弹"),
    (8158, "莉可"): ("莉可丽丝", "莉可麗絲"),
    (8306, "未来"): ("创造属于自己的未来", "创造属于自己的世界未来"),
    (11416, "山新"): ("山新老师配小黑", "百变音怪山大王山新"),
    (2735, "小圆"): ("小圆外传", "超炮小圆痛失首席"),
}


class _AliasIndex:
    """一次读取跨季别名。角色匹配保留原词与模式，撞名和作品上下文统一按规范化词判断。"""

    def __init__(self, con):
        self.characters = defaultdict(list)
        self.allowed = defaultdict(set)
        self.denied = defaultdict(set)
        for row in con.execute("""
            SELECT entity_type, entity_id, term, verdict, match_mode FROM alias ORDER BY alias_id
        """):
            kind, key = row["entity_type"], row["entity_id"]
            if kind == "char":
                self.characters[key].append(row)
            words = self.denied if row["verdict"] == "deny" else self.allowed
            words[kind, key].add(normalize(row["term"]))

    def work_terms(self, ip_id, aid):
        # 与 HeatStore 的搜索词一致，同一作品或所属 IP 的否决均优先。
        ip, anime = ("ip", ip_id), ("anime", str(aid))
        return ((self.allowed.get(ip, set()) | self.allowed.get(anime, set()))
                - self.denied.get(ip, set()) - self.denied.get(anime, set()))


def _ambiguous(con, aliases):
    ips = defaultdict(set)
    for cid, ip, cn, jp in con.execute("SELECT char_id,ip_id,name_cn,name_jp FROM character WHERE ip_id IS NOT NULL"):
        owner = ("char", str(cid))
        names = aliases.allowed.get(owner, set()) - aliases.denied.get(owner, set())
        for key in (normalize(cn), normalize(jp), *names):
            if len(key) >= 3:
                ips[key].add(ip)
    return _COLLISION_3PLUS | {key for key, owners in ips.items() if len(owners) >= 2}


def _terms(row, aliases, blocked, ambiguous):
    names = {normalize(row["name_cn"]): False, normalize(row["name_jp"]): False}
    for a in aliases:
        if a["verdict"] == "allow":
            key = normalize(a["term"])
            names[key] = names.get(key, False) or a["match_mode"] == "bare_ok"
    return {k: bare or (len(k) >= 3 and k not in ambiguous) for k, bare in names.items()
            if k and k not in blocked}


def _official_contexts(con, people, aliases):
    """跨季取正式出演作品及 IP 的名称和别名，不让榜单推断成为简称证据。"""
    contexts = defaultdict(set)
    for cid, ip_id, aid, *names in con.execute("""
        SELECT p.char_id, i.ip_id, a.anime_id, i.name_cn, i.name_jp, a.name_cn, a.name_jp
        FROM appearance p JOIN anime a USING(anime_id) JOIN ip i USING(ip_id)
        WHERE p.char_id IN (SELECT value FROM json_each(?))
          AND p.bgm_relation IS NOT 'bili_inferred'
    """, (json.dumps(list(people)),)):
        contexts[cid].update(k for name in names if len(k := normalize(name)) >= 2)
        contexts[cid].update(k for k in aliases.work_terms(ip_id, aid) if len(k) >= 2)
    return contexts


def _suffixes(name, contexts, denied):
    key = normalize(name)
    suffixes = (key[i:] for i in range(1, len(key) - 1))
    return {s for s in suffixes if s not in denied and not any(s in ctx for ctx in contexts)}


class VideoIndex:
    """初筛、简称统计、归属投票和终评使用同一批有效 BV 与标签。"""

    def __init__(self, pool=(), *, eval_ts=None):
        self._cutoff = eval_ts
        self._clear()
        self.update(pool)

    def _clear(self):
        self._source = []
        self._ids = set()
        self._latest = 0
        self.videos = []
        self.titles = []
        self.tags = []
        self.tagged = defaultdict(set)

    def update(self, pool):
        """传入完整池。通常只索引追加部分，旧记录被替换时同步重建倒排。"""
        source = list(pool)
        if len(source) < len(self._source) or any(x is not y for x, y in zip(source, self._source)):
            self._clear()
        additions = unique_videos(islice(source, len(self._source), None), eval_ts=self._cutoff)
        if not self._ids.isdisjoint(additions):
            self._clear()
            additions = unique_videos(source, eval_ts=self._cutoff)
        self._source = source
        self._ids.update(additions)
        for v in additions.values():
            i = len(self.videos)
            self._latest = max(self._latest, v.pubdate)
            self.videos.append(v)
            self.titles.append(normalize(v.title))
            tags = {normalize(tag) for tag in v.tags}
            self.tags.append(tags)
            for tag in tags:
                self.tagged[tag].add(i)

    def through(self, eval_ts):
        # 晚于截止日的高播放快照不能挤掉同 BV 的早期有效快照。
        # 构建索引时显式指定的窗口是上限，补搜不能按当前时间重新放宽。
        if self._latest <= eval_ts:
            return self
        return VideoIndex(self._source, eval_ts=eval_ts)

    def contains(self, i, keys):
        title, tags = self.titles[i], self.tags[i]
        return any(k in title or k in tags for k in keys)


def _strip_super(title: str, supers: tuple[str, ...]) -> str:
    for st in supers:
        title = title.replace(st, " ")
    return title


@lru_cache(maxsize=256)
def _ascii_name(key):
    # 原文标点和空格仍能分隔英文词，C.C.、U-1146 等内部标点允许省略。
    return re.compile(r"(?<![a-z0-9])" + r"[\W_]*".join(key) + r"(?![a-z0-9])")


def _title_hit(index, i, key, supers):
    if key not in _strip_super(index.titles[i], supers):
        return False
    if key.isascii():
        original = unicodedata.normalize("NFKC", index.videos[i].title).casefold()
        return bool(_ascii_name(key).search(original))
    return True


def _candidates(index, terms, contexts):
    """完整标签独立命中。标题里的番名和同作其他角色长名不能单独证明短名。"""
    prefixes = defaultdict(list)
    titles = index.titles
    needed = {key[:2] for names in terms.values() for key in names if len(key) > 1}
    for i, title in enumerate(titles):
        for prefix in {title[j:j + 2] for j in range(len(title) - 1)} & needed:
            prefixes[prefix].append(i)

    cast = defaultdict(lambda: defaultdict(set))
    for (aid, cid), names in terms.items():
        for word in names:
            if len(word) > 2:
                cast[aid][word].add(cid)
    candidates = defaultdict(dict)
    for (aid, cid), names in terms.items():
        for key, bare in names.items():
            tagged = index.tagged.get(key, set())
            indices = tagged
            if len(key) > 1 and key[:2] in prefixes:
                longer = {c for c in contexts[aid] if len(c) > len(key) and key in c}
                longer.update(_TITLE_HOMONYMS.get((cid, key), ()))
                longer.update(w for w, owners in cast[aid].items()
                              if len(w) > len(key) and key in w and cid not in owners)
                supers = tuple(sorted(longer, key=lambda w: (-len(w), w)))
                indices = tagged.union(i for i in prefixes.get(key[:2], ())
                                       if i not in tagged and _title_hit(index, i, key, supers))
            for i in indices:
                if (cid, index.videos[i].bvid) in _UNRELATED_CHARACTER_VIDEOS:
                    continue
                hits = candidates[i]
                hits[aid, cid] = hits.get((aid, cid), False) or bare
    return candidates


# The videos still document interest in the characters. They do not identify
# this edition: a fan animation from a later arc and a retrospective on a prior film.
_OTHER_EDITION_VIDEOS = {
    (1324, 10459, "BV1Rb4y1Y7Pw"),
    (1865, 11136, "BV1pM4m1S7dg"),
}


def _supplement_context(index, i, aid, cid, targets, titles, evidence_only):
    """补充候选不能借同系列另一版的明确片名取得归属。"""
    if (aid, cid, index.videos[i].bvid) in _OTHER_EDITION_VIDEOS:
        return False
    if index.contains(i, titles[aid]):
        return True
    if cid not in evidence_only:
        return False
    return not any(target.ip_id == targets[aid].ip_id and other != aid
                   and index.contains(i, titles[other]) for other, target in targets.items())


def _edition_tiebreak(index, i, aids):
    """Resolve only a tied pair with an edition phrase, never add a candidate."""
    title = index.titles[i]

    def rival(*phrases):
        return any(phrase in text for text in (title, *index.tags[i]) for phrase in phrases)

    if aids == {166, 167}:
        if ("海贼王gold剧场版" in title or "onepiecefilmgold" in title) and not rival(
                "heartofgold", "黄金之心", "黃金之心", "ハートオブゴールド"):
            return {167}
    elif aids == {113, 241}:
        if re.search(r"柯南episodeone(?![a-z0-9])", title) and not rival(
                "纯黑", "純黑", "純黒", "darkestnightmare"):
            return {241}
    elif aids == {2569, 2639}:
        if "药屋少女的呢喃第3季" in title and not rival(
                "亡妃", "剧场版", "劇場版", "电影", "電影", "映画", "movie"):
            return {2569}
    return aids


def _rank(entries):
    entries.sort(key=lambda e: (-e.score, e.char_id))
    pct = compute_season_percentiles([e.score for e in entries])
    return [replace(e, rank=i, season_pct=p) for i, (e, p) in enumerate(zip(entries, pct), 1)]


class CharacterHeatEngine:
    def __init__(self, db_path=None):
        self.store = HeatStore(db_path)

    def load_season(self, season, *, known_at=None):
        from .appearance_review import additional_cast
        season = season_key(season)
        targets = {t.anime_id: t for t in self.store.character_targets(season) if not t.is_sensitive}
        target_ids = json.dumps(list(targets))
        with ranking_inputs(self.store.db_path) as con:
            # 同 IP 扩展保留没有出演日期的老角色，排除首演在未来季的角色。
            cast = con.execute("""
                WITH screened AS (SELECT * FROM char_screen WHERE season=?)
                SELECT a.anime_id,c.*,s.screen_score FROM anime a JOIN character c
                  ON (a.ip_order IS NOT NULL AND c.ip_id=a.ip_id AND COALESCE((
                        SELECT min(coalesce(w.heat_season || '-01', date(w.heat_date)))
                        FROM appearance p JOIN heat_calendar w ON w.anime_id=p.anime_id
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
            primary = set(people)
            added = set()
            for r in additional_cast(con, targets, terms, season, known_at):
                aid, cid = r["anime_id"], r["char_id"]
                people.setdefault(cid, r)
                terms[aid, cid] = {}
                added.add((aid, cid))
            aliases = _AliasIndex(con)
            ambiguous = _ambiguous(con, aliases)
            denied = {cid: aliases.denied["char", str(cid)] for cid in people}
            official = _official_contexts(con, people, aliases)
            shorts = {cid: _suffixes(people[cid]["name_cn"], ctx, denied[cid])
                      for cid, ctx in official.items() if cid in primary and people[cid]["gender"] in ("M", "F")}
            queries = {}
            for aid, cid in terms:
                t = targets[aid]
                blocked = {normalize(n) for n in (t.title, t.ip_name, t.name_jp)}
                person = people[cid]
                char_aliases = aliases.characters[str(cid)]
                names = _terms(person, char_aliases, blocked | denied[cid], ambiguous)
                terms[aid, cid] = names
                if aid != person["anime_id"]:
                    continue
                name = person["name_cn"]
                key = normalize(name)
                if len(key) > 1 and names.get(key):
                    queries[cid] = name
                    continue
                bare = next((a["term"] for a in char_aliases if a["match_mode"] == "bare_ok"
                             and names.get(normalize(a["term"])) and len(normalize(a["term"])) > 1), None)
                if bare:
                    queries[cid] = bare
                elif key in names:
                    queries[cid] = f"{t.ip_name} {name}"
            side = {r[0] for r in con.execute("""
                SELECT anime_id FROM anime WHERE ip_order IS NULL
                  AND anime_id IN (SELECT value FROM json_each(?))
            """, (target_ids,))}
        return CharacterRoster(targets, people, terms, side, queries, official, shorts,
                               evidence_only=set(people) - primary, additional_pairs=added)

    def score(self, season: str, pool: list[VideoRecord], *,
              anime_scores: dict[int, float] | None = None, **kwargs):
        stamp = kwargs.get("eval_ts")
        cutoff = timeutil.from_ts(stamp) if stamp is not None else None
        return self.load_season(season, known_at=cutoff).score(pool, anime_scores=anime_scores, **kwargs)

    score_season = score


@dataclass
class CharacterRoster:
    targets: dict[int, AnimeTarget]
    people: dict
    terms: dict[tuple[int, int], dict[str, bool]]
    side: set[int]
    queries: dict[int, str]
    official: dict[int, set[str]]
    shorts: dict[int, set[str]]
    work_starts: dict[int, int] = field(default_factory=dict)
    char_starts: dict[int, int] = field(default_factory=dict)
    evidence_only: set[int] = field(default_factory=set)
    additional_pairs: set[tuple[int, int]] = field(default_factory=set)

    def feedback_roster(self):
        """Exclude every supplemental pair from heat-to-catalog attribution."""
        if not self.additional_pairs:
            return self
        return replace(self,
                       people={k: v for k, v in self.people.items() if k not in self.evidence_only},
                       terms={k: v for k, v in self.terms.items() if k not in self.additional_pairs},
                       queries={k: v for k, v in self.queries.items() if k not in self.evidence_only},
                       official={k: v for k, v in self.official.items() if k not in self.evidence_only},
                       shorts={k: v for k, v in self.shorts.items() if k not in self.evidence_only},
                       evidence_only=set(), additional_pairs=set())

    def set_windows(self, windows, fallback, end):
        """每季新建一次名单。共用检索词从最早出演开始，命中后按作品分别过滤。"""
        self.work_starts = {aid: windows[aid][0] if aid in windows else fallback for aid in self.targets}
        self.char_starts = {}
        for aid, cid in self.terms:
            lower = self.work_starts[aid]
            self.char_starts[cid] = min(lower, self.char_starts.get(cid, lower))
        self.queries = {cid: term for cid, term in self.queries.items() if self.char_starts[cid] <= end}
        starts = {}
        for cid, term in self.queries.items():
            lower = self.char_starts[cid]
            for word in (term, *self.shorts.get(cid, ())):
                starts[word] = min(lower, starts.get(word, lower))
        return starts

    @cached_property
    def _contexts(self):
        return {aid: {normalize(k) for k in (*t.search_terms, t.title, t.ip_name, t.name_jp)} - {""}
                for aid, t in self.targets.items()}

    @cached_property
    def _version_titles(self):
        # 同 IP 的别名或共用标题不能证明属于某一版。
        refs = defaultdict(Counter)
        for aid, target in self.targets.items():
            refs[target.ip_id].update(self._contexts[aid])
        return {
            aid: {k for k in (normalize(t.title), normalize(t.name_jp))
                  if len(k) > 1 and refs[t.ip_id][k] == 1 and k != normalize(t.ip_name)}
            for aid, t in self.targets.items()
        }

    @cached_property
    def _side_ip_terms(self):
        # 只排除与当季正篇共用的词。没有正篇竞争的 IP 保持原匹配范围。
        main = defaultdict(set)
        for aid, target in self.targets.items():
            if aid not in self.side:
                main[target.ip_id].update(self._contexts[aid])
        return {aid: ({normalize(self.targets[aid].ip_name)}
                      | (self._contexts[aid] & main[self.targets[aid].ip_id])) - {""}
                for aid in self.side}

    @cached_property
    def _side_contexts(self):
        # 外传的专有标题优先于同 IP 共用词，避免正篇借共用词命中外传。
        return {aid: self._contexts[aid] - shared - {"剧场版", "电影", "外传"}
                for aid, shared in self._side_ip_terms.items()}

    def _self_titled_scores(self, anime_scores):
        if not anime_scores:
            return {}
        return {cid: anime_scores[aid] * coeff
                for cid, coeff in SELF_TITLED_COEFFICIENTS.items()
                if cid in self.people and cid not in self.evidence_only
                and (aid := self.people[cid]["anime_id"]) in anime_scores}

    def search_plan(self, boards, weekly, *, anime_scores: dict[int, float] | None = None,
                    selected: list[int] | None = None):
        derived = self._self_titled_scores(anime_scores)
        limit, extra = (10, 3) if weekly else (20, 5)
        plan = []
        for board, quota in zip(boards, (6, 6) if weekly else (13, 12)):
            eligible = [e for e in board if e.char_id in self.queries and e.char_id not in derived]
            head = [e.char_id for e in eligible if e.score > 0][:quota]
            rest = sorted((e.char_id for e in eligible[len(head):]),
                          key=lambda cid: -(self.people[cid]["screen_score"] or 0))
            for i, cid in enumerate((head + rest)[:limit]):
                if selected is not None:
                    selected.append(cid)
                term = self.queries[cid]
                plan.append((term, "click", 1))
                if i < extra:
                    plan.append((term, "totalrank", 1) if weekly else (term, "click", 2))
        return plan

    @cached_property
    def _short_owners(self):
        owners = defaultdict(set)
        for cid, words in self.shorts.items():
            for word in words:
                owners[word].add(cid)
        for (_, cid), names in self.terms.items():
            for word in names:
                if word in owners:
                    owners[word].add(cid)
        return owners

    def _short_hits(self, index, cid):
        for word in self.shorts.get(cid, ()):
            for i in index.tagged.get(word, ()):
                if (cid, index.videos[i].bvid) in _UNRELATED_CHARACTER_VIDEOS:
                    continue
                if index.videos[i].pubdate < self.char_starts.get(cid, 0):
                    continue
                if not index.contains(i, self.official[cid]):
                    continue
                # 同条投稿内的简称有多个候选时，不靠简称补分或补搜。
                # 主名和显式别名仍由 _candidates 独立匹配。
                if any(other != cid and index.contains(i, self.official.get(other, ()))
                       for other in self._short_owners[word]):
                    continue
                yield word, i

    def short_plan(self, index, selected, searched, *, eval_ts=None):
        index = index.through(timeutil.ts() if eval_ts is None else eval_ts)
        plan = []
        seen = set(searched)
        for cid in selected:
            counts = Counter(word for word, _ in self._short_hits(index, cid))
            if counts:
                word = min(counts, key=lambda s: (-counts[s], -len(s), s))
                query = (word, "click", 1)
                if query not in seen:
                    seen.add(query)
                    plan.append(query)
        return plan

    def score(self, pool: list[VideoRecord] | VideoIndex, *, eval_ts: int | None = None,
              half_days: float = SEASONAL_HALF_DAYS, baseline: dict | None = None,
              top_k_videos: int = 3, drop_zero: bool = False, include_shorts: bool = True,
              anime_scores: dict[int, float] | None = None,
              merge_identities: bool = True, feedback: bool = False) -> tuple[list[ScoredEntry], list[ScoredEntry]]:
        targets, people, terms = self.targets, self.people, self.terms
        identities = {alt: main for alt, main in RANKING_IDENTITIES.items()
                      if merge_identities and main in people and alt in people}
        if eval_ts is None:
            eval_ts = timeutil.ts()
        index = pool.through(eval_ts) if isinstance(pool, VideoIndex) else VideoIndex(pool, eval_ts=eval_ts)
        pool = index.videos
        derived = self._self_titled_scores(anime_scores)
        if derived:
            terms = {key: names for key, names in terms.items() if key[1] not in derived}
        if baseline is None:
            baseline = compute_dynamic_baseline(pool)
        contexts, specific = self._contexts, self._side_contexts
        main = {aid: words for aid, words in contexts.items() if aid not in specific}
        hits_by_char = defaultdict(set)
        owners = defaultdict(Counter)
        feedback_votes = {}
        candidates = _candidates(index, terms, contexts)
        for i in sorted(candidates):
            explicit = {aid for aid, keys in specific.items() if index.contains(i, keys)}
            for aid, shared in self._side_ip_terms.items():
                if (index.contains(i, shared)
                        and index.contains(i, ("剧场版", "电影", "映画", "大电影", "外传"))):
                    explicit.add(aid)
            # 外传仍全部检查，防止同 IP 正篇抢走归属。正篇先查本条命中角色
            # 的作品；仅裸名且本作无上下文时，才需要检查其他作品是否排斥它。
            relevant = {aid for aid, _ in candidates[i] if aid in main}
            context = explicit | {aid for aid in relevant if index.contains(i, main[aid])}
            if not context:
                if not any(candidates[i].values()):
                    continue
                if any(aid not in relevant and index.contains(i, keys) for aid, keys in main.items()):
                    continue
            side_ips = {targets[aid].ip_id for aid in explicit}
            matched = defaultdict(set)
            for (aid, cid), standalone in candidates[i].items():
                if pool[i].pubdate < self.work_starts.get(aid, 0):
                    continue
                if context and aid not in context:
                    continue
                if targets[aid].ip_id in side_ips and aid not in explicit:
                    continue
                if (aid, cid) in self.additional_pairs:
                    # A bare name cannot transfer interest to a crossover or recut.
                    if aid not in context:
                        continue
                    if not _supplement_context(index, i, aid, cid, targets,
                                               self._version_titles, self.evidence_only):
                        continue
                if standalone or aid in context:
                    # 各身份独立通过作品、日期和上下文校验后，同一 BV 只投一次票。
                    matched[identities.get(cid, cid)].add(aid)
            for cid, aids in matched.items():
                hits_by_char[cid].add(i)
                # 同一角色出演同 IP 多部正篇时，完整版本名优先于共用 IP 词。
                # 只有泛指或同时提到两版时仍保留并列，最终平票沿用默认归属。
                if len(aids) > 1 and len({targets[aid].ip_id for aid in aids}) == 1:
                    versions = {aid for aid in aids if index.contains(i, self._version_titles[aid])}
                    aids = versions or _edition_tiebreak(index, i, aids)
                owners[cid].update(aid for aid in aids if (aid, cid) in terms)
                if feedback and len(aids) == 1:
                    feedback_votes[cid, pool[i].bvid] = next(iter(aids))

        # 简称只补视频，不为某部作品投归属票。按池序合并，避免重复计分。
        if include_shorts:
            for cid in self.shorts:
                if cid not in derived:
                    for _, i in self._short_hits(index, cid):
                        hits_by_char[identities.get(cid, cid)].add(i)

        boards = {"M": [], "F": []}
        by_anime = defaultdict(list)
        for cid, r in people.items():
            if cid in identities or r["gender"] not in boards:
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
                [pool[i] for i in sorted(hits_by_char[cid])], baseline,
                half_days=half_days, eval_ts=eval_ts)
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
                if feedback:
                    # A tie or another edition’s video cannot justify adding this pair.
                    top = tuple(v for v in top if feedback_votes.get((cid, v.bvid)) == aid)
                boards[r["gender"]].append(ScoredEntry(
                    aid, r["bgm_char_id"], targets[aid].ip_id, r["name_cn"], score, 0, 0.,
                    raw.video_count, raw.up_count, top_videos=top, char_id=cid))
        return _rank(boards["M"]), _rank(boards["F"])
