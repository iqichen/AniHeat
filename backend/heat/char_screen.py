"""角色初筛。JSON 缓存按 subjects/characters 两组 ID 和完整中文名索引。
提供 --bgm-cache 时只读该文件，缺记录报错；--tag-cache 缺项默认 0，--fetch-tags 可联网补齐。
"""
from __future__ import annotations

import argparse
import json
import re
from collections import defaultdict
from concurrent.futures import ThreadPoolExecutor
from dataclasses import dataclass, replace
from math import log1p, sqrt
from pathlib import Path

import requests

from backend.animedb.bgm_common import API, Bgm
from backend.heat_index.schema import season_key
from backend.lib import db, timeutil

from .schema import read_only, read_write
from .scoring import compute_video_relevance, normalize
from .store import HeatStore

V1 = Path(db.DATA_DIR) / "archive/v1/anime.db"


def _gender(value):
    key = str(value or "").strip().casefold()
    if key in ("男", "男性", "m", "male"):
        return "M"
    if key in ("女", "女性", "f", "female"):
        return "F"
    return "X" if key in ("x", "other", "其他", "其它", "无性", "中性", "双性", "non-binary") else "U"


def _fields(detail):
    fields = defaultdict(list)
    for item in detail.get("infobox") or ():
        values = item.get("value")
        for value in values if isinstance(values, list) else [values]:
            if isinstance(value, dict):
                value = value.get("v")
            if isinstance(value, str) and value.strip():
                fields[item["key"]].append(value.strip())
    return fields


def _reference(path):
    by_id, by_name = {}, {}
    if path and Path(path).is_file():
        with read_only(path) as con:
            for r in con.execute("SELECT bgm_char_id,name_cn,name_jp,gender,aliases FROM character"):
                by_id[r["bgm_char_id"]] = r
                for name in (r["name_cn"], r["name_jp"]):
                    key = normalize(name)
                    if key:
                        by_name[key] = r if key not in by_name or by_name[key] is r else None
    return by_id, by_name


@dataclass(frozen=True)
class Candidate:
    anime_id: int
    ip_id: str
    bgm_char_id: int
    name_cn: str
    name_jp: str
    gender: str
    aliases: tuple[tuple[str, str], ...]
    collects: int
    comments: int
    tag_use: int
    relation: str
    active_w: float
    source_id: int
    screen_score: float = 0.0
    decision: str = "drop"

    @property
    def pop(self):
        return self.collects + 2.0 * self.comments


def _cache(path):
    return json.loads(Path(path).read_text(encoding="utf-8-sig")) if path else {}


class CharacterScreener:
    def __init__(self, db_path=None, *, v1_ref=V1, bgm_cache=None, tag_cache=None, fetch_tags=False):
        self.store = HeatStore(db_path)
        self.by_id, self.by_name = _reference(v1_ref)
        self.bgm = None if bgm_cache else Bgm()
        self.cache = _cache(bgm_cache)
        self.tags = _cache(tag_cache)
        self.fetch_tags = fetch_tags

    def _get(self, kind, key):
        group = self.cache.setdefault(kind, {})
        if str(key) not in group:
            if self.bgm is None:
                raise KeyError(f"Bangumi 缓存缺少 {kind}/{key}")
            group[str(key)] = (self.bgm.characters(key) if kind == "subjects" else
                               self.bgm.get("character", key, f"{API}/characters/{key}") or {})
        return group[str(key)]

    def _tag(self, name):
        if not name:
            return 0
        if self.fetch_tags and name not in self.tags:
            response = requests.get("https://api.bilibili.com/x/tag/info",
                                    params={"tag_name": name}, timeout=15)
            response.raise_for_status()
            self.tags[name] = response.json().get("data") or {}
        value = self.tags.get(name, 0)
        if isinstance(value, dict):
            value = (value.get("data") or value).get("count", {}).get("use", 0)
        return max(0, int(value or 0))

    def _heat(self, season, targets):
        with read_only(self.store.db_path) as con:
            scores = dict(con.execute("""
                SELECT anime_id,score FROM ranking_run JOIN ranking_entry USING(run_id)
                WHERE season=? AND period_type='seasonal' AND is_current=1 AND status<>'draft'
                  AND entity_type='anime' AND anime_id IS NOT NULL
            """, (season,)))
        peak = max(scores.values(), default=0) or 1
        heat = {key: value / peak for key, value in scores.items()}
        if any(t.anime_id not in heat for t in targets):
            # 两种信号量纲不同，池内按全季最高聚合值归一化，只填缺项。
            totals = defaultdict(float)
            for v in self.store.season_videos(season):
                for t in targets:
                    coef, _ = compute_video_relevance({"title": v.title, "tags": v.tags}, t, [])
                    totals[t.anime_id] += coef * sqrt(max(0, v.play))
            peak = max(totals.values(), default=0) or 1
            for t in targets:
                heat.setdefault(t.anime_id, totals[t.anime_id] / peak)
        return heat

    def _candidate(self, t, source, item):
        if not item.get("has_cv", bool(item.get("actors"))):
            return None
        cid = int(item["id"])
        detail = self._get("characters", cid)
        stat = detail.get("stat") or {}
        collects, comments = int(stat.get("collects") or 0), int(stat.get("comments") or 0)
        relation = item.get("relation") or ""
        cameo = relation in ("客串", "背景")
        if cameo and collects < 1000:
            return None
        old = source != t.anime_id
        if old and relation != "主角" and collects < 1000:
            return None
        fields = _fields(detail)
        jp = detail.get("name") or item.get("name") or ""
        cn = next(iter(fields["简体中文名"]), "") or detail.get("name_cn") or item.get("name_cn") or ""
        ref = self.by_id.get(cid) or self.by_name.get(normalize(cn)) or self.by_name.get(normalize(jp))
        gender = _gender(detail.get("gender") or next(iter(fields["性别"]), ""))
        extra = detail.get("aliases") or []
        if isinstance(extra, str):
            extra = [extra]
        aliases = [(a, "bgm") for a in (*fields["别名"], *extra)]
        if ref:
            if ref["name_cn"] and re.search(r"[一-鿿]", ref["name_cn"]):
                if cn and cn != ref["name_cn"]:
                    aliases.append((cn, "bgm"))
                cn = ref["name_cn"]
            if _gender(ref["gender"]) != "U":
                gender = _gender(ref["gender"])
            raw = ref["aliases"] or "[]"
            try:
                names = json.loads(raw)
            except ValueError:
                names = [raw]
            if isinstance(names, list):
                aliases.extend((a, "v1_ref") for a in names if isinstance(a, str)
                               and 2 <= len(normalize(a)) <= 16 and re.search(r"[一-鿿]", a)
                               and not re.search(r"列表|动画|漫画|角色|[ぁ-ヿ]", a))
        if not (cn or jp):
            return None
        return Candidate(t.anime_id, t.ip_id, cid, cn or jp, jp, gender, tuple(aliases),
                         collects, comments, self._tag(cn), relation, .85 if old else .90 if cameo else 1., source)

    def _prefetch(self, kind, keys):
        if self.bgm is None:
            return
        group = self.cache.setdefault(kind, {})
        missing = [k for k in dict.fromkeys(keys) if k and str(k) not in group]
        if not missing:
            return
        import httpx
        headers = {"User-Agent": "aniheat/2.2 (https://github.com/aniheat)", "Accept": "application/json"}
        client = httpx.Client(headers=headers, timeout=12)
        def fetch(k):
            url = f"{API}/subjects/{k}/characters" if kind == "subjects" else f"{API}/characters/{k}"
            for _ in range(2):
                try:
                    r = client.get(url)
                    if r.status_code == 200:
                        return str(k), r.json()
                    if r.status_code == 404:
                        return str(k), ([] if kind == "subjects" else {})
                except Exception:
                    pass
            return str(k), ([] if kind == "subjects" else {})
        try:
            with ThreadPoolExecutor(max_workers=10) as pool:
                for k, val in pool.map(fetch, missing):
                    group[k] = val
        finally:
            client.close()

    def _want_fetch(self, item, total_cast):
        if not item.get("has_cv", bool(item.get("actors"))):
            return False
        rel = item.get("relation") or ""
        if rel in ("客串", "背景") and total_cast > 30 and int(item["id"]) not in self.by_id:
            return False
        return True

    def _cast(self, t, heat):
        current = self._get("subjects", t.bgm_id) if t.bgm_id else []
        seen = {int(item["id"]) for item in current}
        want_cur = [item for item in current if self._want_fetch(item, len(current))]
        self._prefetch("characters", [int(item["id"]) for item in want_cur])
        cast = {c.bgm_char_id: c for item in want_cur if (c := self._candidate(t, t.anime_id, item))}
        if heat >= .35:
            with read_only(self.store.db_path) as con:
                previous = con.execute("""
                    SELECT p.anime_id,p.bgm_id FROM anime a JOIN anime p ON p.ip_id=a.ip_id
                    WHERE a.anime_id=? AND p.ip_order<a.ip_order AND p.bgm_id IS NOT NULL
                    ORDER BY p.ip_order DESC
                """, (t.anime_id,)).fetchall()
            self._prefetch("subjects", [bgm for _, bgm in previous])
            for aid, bgm in previous:
                items = self._get("subjects", bgm)
                want_prev = [it for it in items if int(it["id"]) not in seen and self._want_fetch(it, len(items))
                             and (it.get("relation") == "主角" or int(it["id"]) in self.by_id)]
                self._prefetch("characters", [int(it["id"]) for it in want_prev])
                for item in want_prev:
                    if (c := self._candidate(t, aid, item)):
                        cast.setdefault(c.bgm_char_id, c)
        return list(cast.values())

    def screen(self, season: str, top_k: int = 110, *, apply=False) -> list[Candidate]:
        season = season_key(season)
        if top_k < 0 or not re.fullmatch(r"\d{4}-(01|04|07|10)", season):
            raise ValueError((season, top_k))
        targets = self.store.character_targets(season)
        heat = self._heat(season, targets)
        active_targets = [t for t in targets if heat.get(t.anime_id, 0) > 0]
        self._prefetch("subjects", [t.bgm_id for t in active_targets if t.bgm_id])
        rows = []
        for t in active_targets:
            h = heat[t.anime_id]
            cast = self._cast(t, h)
            total = sum(c.pop + 25 for c in cast)
            for c in cast:
                share = (c.pop + 25) / total
                score = h * c.active_w * (c.pop + 15)**.30 * share**.30 * sqrt(log1p(c.tag_use) + 2)
                rows.append(replace(c, screen_score=score))
        rows.sort(key=lambda c: (-c.screen_score, c.bgm_char_id, c.anime_id))
        # 同一人可有多条出演快照，只占一个名额。
        keep = set(list(dict.fromkeys(c.bgm_char_id for c in rows))[:top_k])
        rows = [replace(c, decision="keep") if c.bgm_char_id in keep else c for c in rows]
        if apply and rows:
            self._save(season, rows)
        return rows

    def _save(self, season, rows):
        now = timeutil.iso()
        kept_rows = [c for c in rows if c.decision == "keep"]
        with read_write(self.store.db_path) as con:
            con.execute("BEGIN IMMEDIATE")
            con.execute("DELETE FROM char_screen WHERE season=? AND decision<>'manual'", (season,))
            for c in kept_rows:
                key = con.execute("""
                    INSERT INTO character(ip_id,bgm_char_id,name_cn,name_jp,gender,updated_at)
                    VALUES(?,?,?,?,?,?) ON CONFLICT(bgm_char_id) DO UPDATE SET
                      name_cn=CASE WHEN character.name_cn=character.name_jp THEN excluded.name_cn
                                   ELSE character.name_cn END,
                      name_jp=coalesce(nullif(excluded.name_jp,''),character.name_jp),
                      gender=CASE WHEN character.gender='U' THEN excluded.gender ELSE character.gender END,
                      updated_at=excluded.updated_at RETURNING char_id
                """, (c.ip_id, c.bgm_char_id, c.name_cn, c.name_jp, c.gender, now)).fetchone()[0]
                con.execute("""
                    INSERT INTO appearance(anime_id,char_id,has_cv,bgm_relation) VALUES(?,?,1,?)
                    ON CONFLICT(anime_id,char_id) DO UPDATE SET has_cv=1,bgm_relation=excluded.bgm_relation
                """, (c.source_id, key, c.relation))
                con.execute("""
                    INSERT INTO char_screen(season,anime_id,char_id,bgm_collects,bgm_comments,bili_tag_use,
                        has_cv,screen_score,decision,screened_at) VALUES(?,?,?,?,?,?,?,?,?,?)
                    ON CONFLICT(season,anime_id,char_id) DO NOTHING
                """, (season, c.anime_id, key, c.collects, c.comments, c.tag_use,
                      int(c.source_id == c.anime_id), c.screen_score, c.decision, now))
                denies = {normalize(r["term"]) for r in self.store._aliases(con, "char", key)
                          if r["verdict"] == "deny"}
                for term, origin in c.aliases:
                    if not isinstance(term, str) or not (norm := normalize(term)) or norm in denies:
                        continue
                    self.store._put_alias(con, "char", key, term, origin, "allow", "exact", now)


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--season", required=True)
    parser.add_argument("--top-k", type=int, default=110)
    parser.add_argument("--v1-ref", default=V1)
    parser.add_argument("--bgm-cache", help='JSON {"subjects":{"123":[...]}, "characters":{"456":{...}}}')
    parser.add_argument("--tag-cache", help='JSON {"完整中文名":123}')
    parser.add_argument("--fetch-tags", action="store_true")
    parser.add_argument("--apply", action="store_true")
    args = parser.parse_args()
    engine = CharacterScreener(v1_ref=args.v1_ref, bgm_cache=args.bgm_cache,
                               tag_cache=args.tag_cache, fetch_tags=args.fetch_tags)
    for c in engine.screen(args.season, args.top_k, apply=args.apply):
        print(c.decision, f"{c.screen_score:.6f}", c.anime_id, c.bgm_char_id, c.name_cn, c.gender)


if __name__ == "__main__":
    main()
