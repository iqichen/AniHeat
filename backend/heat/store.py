from __future__ import annotations

import json
import re
import unicodedata
from collections.abc import Sequence
from dataclasses import astuple, replace
from datetime import date
from pathlib import Path

from backend.db_v2.v2_schema import season_key
from anidb import CATALOG, facts
from backend.lib import db, timeutil

from .models import AliasProfile, AnimeTarget, BoardResult, ScoredEntry
from .schema import ranking_inputs, read_write
from .scoring import derive_search_terms, extract_movie_signals, movie_core, normalize, valid_movie_primary


def _json(value) -> str:
    return json.dumps(value, ensure_ascii=False, allow_nan=False)


def _date(value) -> str | None:
    try:
        return date.fromisoformat(str(value)[:10]).isoformat()
    except ValueError:
        return None


def _is_film(kind: str | None) -> bool:
    return (kind or "").strip().lower() in ("剧场版", "劇場版", "电影", "movie", "映画")


def _target(row: dict, aliases: list) -> AnimeTarget:
    ip = row["ip_name"] or row["name_cn"] or row["name_jp"] or ""
    title = row["name_cn"] or ip
    kind = row["type"] or ""
    is_film = _is_film(kind)
    movie = row["works"] > 1 and is_film
    # Untyped side entries also use the conservative Bili primary filter.
    filter_primary = is_film or (not kind and row.get("ip_order") is None)
    primary = None
    blocked = {normalize(r["term"]) for r in aliases if r["verdict"] == "deny"}
    main = not is_film and row.get("ip_order") is not None
    manual, auto, fallback, ip_aliases = [], [], [], []
    for r in aliases:
        term = r["term"]
        if r["verdict"] != "allow" or normalize(term) in blocked:
            continue
        if r["origin"] == "v1_ref" and (not 2 <= len(term) <= 16
                                        or re.search(r"漫画|轻小说|角色|列表|[ぁ-ヿ가-힣]", term)):
            continue
        if r["origin"] == "bili" and r["entity_type"] == "anime":
            if filter_primary and not valid_movie_primary(term):
                continue
            primary = primary or term
        if movie and r["entity_type"] == "ip":
            if movie_core(term):
                ip_aliases.append(term)
            continue
        if main and r["origin"] == "anilist":
            fallback.append(term)
        else:
            (manual if r["origin"] == "manual" else auto).append(term)
    if normalize(ip) not in blocked and not re.search(r"[\u3040-\u30ff]", ip):
        # Reserve the series name ahead of imported translations. Primary
        # and manual terms still win, and the four-query limit is unchanged.
        auto.insert(0 if main else len(auto), ip)
    auto.extend(fallback)
    primary = primary or title
    terms = derive_search_terms(title if movie else primary, ip, auto, manual, movie,
                                movie_primary=primary)
    if movie:
        terms = tuple(dict.fromkeys((*terms, ip, *ip_aliases)))
    # Unnumbered editions can share a search term with an ongoing main series.
    # Only narrow attribution when the catalog also supplies a distinct subtitle.
    side_signals = ()
    if not is_film and row.get("ongoing_main") and normalize(title).startswith(normalize(ip)):
        core = movie_core(title, ip).removesuffix("的故事")
        if len(core) >= 3 and core not in blocked:
            side_signals = (core,)
            native = (row["name_jp"] or "").strip()
            key = normalize(native)
            if key and key not in blocked and key not in {normalize(ip), normalize(row["ip_jp"])}:
                terms = tuple(dict.fromkeys((*terms, native)))
                # A review can use the local series name with the original subtitle.
                prefix, _, suffix = native.rpartition(" ")
                if prefix and len(suffix) >= 5 and normalize(row["ip_jp"]).startswith(normalize(prefix)):
                    key = normalize(suffix)
                if key and key not in blocked:
                    side_signals += (key,)
    terms = tuple(s for s in terms if normalize(s) not in blocked and (not is_film or movie_core(s)))
    return AnimeTarget(row["anime_id"], row["bgm_id"], row["ip_id"], ip, title,
                       row["name_jp"] or row["ip_jp"] or "", kind, _date(row.get("heat_date", row["start_date"])),
                       row.get("heat_season", row["season"]) or "", movie, terms,
                       extract_movie_signals(title, ip) if movie else (), row.get("ban_status") or "none",
                       is_sensitive=bool(row["is_sensitive"]), ip_aliases=tuple(ip_aliases),
                       heat_basis=row.get("heat_basis"), blocked_terms=tuple(sorted(blocked)),
                       side_signals=side_signals, cast_names=() if main else None)


class HeatStore:
    def __init__(self, db_path=None):
        self.db_path = Path(db_path or db.ANIME_DB)

    def _targets(self, condition: str, args: tuple) -> list[AnimeTarget]:
        with ranking_inputs(self.db_path) as con:
            rows = con.execute(f"""
                SELECT a.*, h.heat_date, h.heat_season, h.basis AS heat_basis,
                       i.name_cn AS ip_name, i.name_jp AS ip_jp,
                       a.ip_order IS NULL AND EXISTS (
                           SELECT 1 FROM anime m WHERE m.ip_id=a.ip_id AND m.ip_order IS NOT NULL
                               AND m.is_ongoing=1 AND m.season <= h.heat_season
                       ) AS ongoing_main,
                       (SELECT count(*) FROM anime x WHERE x.ip_id=a.ip_id) AS works
                FROM anime a JOIN ip i USING(ip_id) JOIN heat_calendar h USING(anime_id) WHERE {condition}
                ORDER BY h.heat_date IS NULL, h.heat_date, a.anime_id
            """, args)
            targets = []
            ip_terms = {}
            films = {}
            for r in rows:
                key = r["ip_id"]
                if key not in ip_terms:
                    ip_terms[key] = self._aliases(con, "ip", key)
                terms = self._aliases(con, "anime", r["anime_id"])
                target = _target(dict(r), terms + ip_terms[key])
                if target.is_franchise_movie:
                    # Include films outside the requested season or single-anime lookup.
                    if key not in films:
                        films[key] = [row["name_cn"] for row in con.execute(
                            "SELECT name_cn, type FROM anime WHERE ip_id=?", (key,))
                            if _is_film(row["type"]) and row["name_cn"]]
                    own = movie_core(target.title, target.ip_name)
                    siblings = {movie_core(title, target.ip_name) for title in films[key]} - {"", own}
                    # The unstripped titles distinguish numbered chapters and
                    # short fragments that are unsafe as standalone exclusions.
                    full = {normalize(title) for title in films[key]}
                    full = {s for s in full if s and s not in normalize(target.title)}
                    target = replace(target, sibling_movie_subtitles=tuple(sorted(siblings)),
                                     sibling_movie_titles=tuple(sorted(full, key=lambda s: (-len(s), s))))
                targets.append(target)
            names = {t.ip_id: set() for t in targets if t.cast_names is not None}
            if names:
                for ip, name in con.execute("""
                    SELECT ip_id,name_cn FROM character WHERE status='active'
                    AND ip_id IN (SELECT value FROM json_each(?))
                """, (_json(list(names)),)):
                    if len(key := normalize(name)) >= 2:
                        names[ip].add(key)
            return [replace(t, cast_names=tuple(sorted(names[t.ip_id])))
                    if t.cast_names is not None else t for t in targets]

    def load_season_targets(self, season: str) -> list[AnimeTarget]:
        return self._targets("h.heat_season=?", (season_key(season),))

    def character_targets(self, season: str) -> list[AnimeTarget]:
        key = season_key(season)
        return self._targets("""
            h.heat_season=? OR (a.is_ongoing=1 AND
                (h.heat_season <= ? OR (h.heat_season IS NULL AND date(h.heat_date) < date(? || '-01', '+3 months'))))
        """, (key, key, key))

    def load_ip_target(self, ip_id_or_anime_id: str | int | None, *,
                       by: str | None = None) -> AnimeTarget | None:
        key = ip_id_or_anime_id
        if key is None:
            return None
        if by is not None:
            if by not in ("ip_id", "anime_id", "bgm_id"):
                raise ValueError(by)
            rows = self._targets(f"a.{by}=?", (key,))
            return rows[0] if rows else None
        if isinstance(key, str):
            rows = self._targets("a.ip_id=?", (key,))
            if rows or not key.isdecimal():
                return rows[0] if rows else None
        rows = self._targets("a.anime_id=? OR a.bgm_id=?", (int(key), int(key)))
        return next((t for t in rows if t.anime_id == int(key)), rows[0] if rows else None)

    def ip_dates(self, ip_id: str) -> list[str]:
        with ranking_inputs(self.db_path) as con:
            return sorted({day for r in con.execute(
                "SELECT DISTINCT heat_date FROM anime JOIN heat_calendar USING(anime_id) WHERE ip_id=?",
                (ip_id,)) if (day := _date(r[0]))})

    def pending_ips(self, fresh_days: int, ids: set[str] | None = None) -> list[str]:
        with ranking_inputs(self.db_path) as con:
            rows = con.execute("""
                SELECT ip_id, max(substr(h.heat_date,1,10)) AS last_start
                FROM anime a JOIN ip USING(ip_id) JOIN heat_calendar h USING(anime_id)
                WHERE a.is_sensitive=0 AND date(h.heat_date) IS NOT NULL AND substr(h.heat_date,1,10) <= ?
                GROUP BY ip_id ORDER BY last_start DESC, ip_id
            """, (timeutil.today_str(),)).fetchall()
        pending = {r["ip_id"]: r["last_start"] for r in rows if ids is None or r["ip_id"] in ids}
        if fresh_days > 0 and pending:
            cutoff = timeutil.ts() - fresh_days * 86400
            with ranking_inputs(self.db_path) as con:
                for row in con.execute("""
                    SELECT ip_id, max(CAST(strftime('%s', captured_at) AS INTEGER)) AS latest FROM ip_metric_snapshot
                    WHERE source='bili_v2' AND bili_heat IS NOT NULL
                      AND quality IN ('measured','confirmed_empty','rule_override')
                    GROUP BY ip_id
                """):
                    ip = row["ip_id"]
                    if ip in pending and row["latest"] is not None:
                        stamp = row["latest"]
                        if stamp >= cutoff and timeutil.from_ts(stamp).date().isoformat() >= pending[ip]:
                            del pending[ip]
        return list(pending)

    def _current_for_publish(self, con, result: BoardResult):
        """在写锁内读取当前榜，供调度复核和本次版本切换使用。"""
        return con.execute("""
            SELECT run_id, as_of, status, algorithm_version, created_at, stats_json
            FROM ranking_run WHERE season=? AND period_type=? AND is_current=1
        """, (result.season, result.period_type)).fetchone()

    def publish_board(self, result: BoardResult, males: Sequence[ScoredEntry] | None = None,
                      females: Sequence[ScoredEntry] | None = None, *,
                      appearance_boards: tuple[Sequence[ScoredEntry], Sequence[ScoredEntry]] = ((), ())) -> int:
        season, period = result.season, result.period_type
        key = season
        stamp = timeutil.parse(result.as_of)
        if not stamp:
            raise ValueError(result.as_of)
        if period == "weekly":
            year, week, _ = stamp.isocalendar()
            key = f"{year}-W{week:02}"
        now = timeutil.iso()
        with read_write(self.db_path) as con:
            con.execute("BEGIN IMMEDIATE")
            current = self._current_for_publish(con, result)
            current_stamp = timeutil.parse(current["as_of"]) if current else None
            promote = current_stamp is None or stamp >= current_stamp
            base_run = None
            if period == "weekly":
                row = con.execute("""
                    SELECT run_id FROM ranking_run
                    WHERE season=? AND period_type='weekly' AND status<>'draft'
                      AND julianday(as_of) <= julianday(?) - 0.5
                    ORDER BY julianday(as_of) DESC, run_id DESC LIMIT 1
                """, (season, result.as_of)).fetchone()
                if row:
                    base_run = row["run_id"]
            if base_run is None and promote and current and current["status"] != "draft":
                base_run = current["run_id"]
            previous = {}
            if base_run is not None:
                previous = {(r["entity_type"], r["entity_id"]): r for r in con.execute("""
                    SELECT entity_type,entity_id,rank,score FROM ranking_entry
                    WHERE run_id=? AND entity_type IN ('anime','char_m','char_f')
                """, (base_run,))}
            if promote and current:
                con.execute("UPDATE ranking_run SET is_current=0 WHERE run_id=?", (current["run_id"],))
            run = con.execute("""
                INSERT INTO ranking_run(season,period_type,period_key,as_of,half_days,algorithm_version,
                                        baseline_json,stats_json,created_at,is_current) VALUES(?,?,?,?,?,?,?,?,?,?)
            """, (season, period, key, result.as_of, result.half_days, result.algorithm_version,
                  _json(result.baseline), _json(result.stats), now, promote)).lastrowid
            for e in result.entries:
                if "SENSITIVE" in e.flags:
                    self._write_entry(con, run, "anime", e)
                    continue
                old = previous.get(("anime", str(e.anime_id)))
                self._write_entry(con, run, "anime", self._with_delta(e, old))
            for kind, entries in (("char_m", males), ("char_f", females)):
                for e in entries or ():
                    if e.score > 0:
                        old = previous.get((kind, str(e.char_id))) if e.char_id is not None else None
                        self._write_entry(con, run, kind, self._with_delta(e, old))
            if period == "seasonal" and promote:
                if males is not None and females is not None:
                    # 缺少独立的主名/显式别名证据时，不回退到含简称的展示榜。
                    self.sync_appearances_from_heat(con, *appearance_boards)
                con.execute("""
                    DELETE FROM ranking_run
                    WHERE season=? AND period_type='seasonal' AND is_current=0 AND run_id<>?
                """, (season, run))
            if Path(self.db_path).resolve() == CATALOG:
                facts.record_videos(con, run)
            return run

    @staticmethod
    def sync_appearances_from_heat(con, males, females, *, min_ups: int = 5, top_n: int = 30) -> int:
        """仅接收原补搜池的主名/显式别名榜，补录漏挂的 appearance。"""
        rows = [
            (e.anime_id, e.char_id, 1, "bili_inferred")
            for board in (males[:top_n], females[:top_n])
            for e in board
            if e.anime_id and e.char_id and e.up_count >= min_ups and e.score > 0
        ]
        if not rows:
            return 0
        before = con.total_changes
        if con.execute("PRAGMA table_info(fact_claim)").fetchone():
            for aid, cid, _, _ in rows:
                if not con.execute("SELECT 1 FROM appearance WHERE anime_id=? AND char_id=?", (aid, cid)).fetchone():
                    evidence = con.execute("""
                        SELECT v.bvid FROM ranking_top_video v JOIN ranking_run r USING(run_id)
                        JOIN ranking_entry e USING(run_id,entity_type,entity_id)
                        WHERE e.anime_id=? AND e.char_id=? AND r.is_current=1 AND v.bvid<>''
                        ORDER BY r.as_of DESC, v.position LIMIT 1
                    """, (aid, cid)).fetchone()
                    if evidence:
                        facts.submit(con, "appearance", f"{aid}/{cid}", "relation", "bili_inferred",
                                     f"https://www.bilibili.com/video/{evidence[0]}")
            return con.total_changes - before
        con.executemany(
            "INSERT OR IGNORE INTO appearance(anime_id,char_id,has_cv,bgm_relation) VALUES(?,?,?,?)",
            rows,
        )
        return con.total_changes - before

    @staticmethod
    def _with_delta(e: ScoredEntry, old) -> ScoredEntry:
        delta = old["rank"] - e.rank if old else None
        change = (e.score / old["score"] - 1) * 100 if old and old["score"] else None
        flags = [f for f in e.flags if f not in {"NEW", "RISING", "BREAKOUT"}]
        if not old:
            flags.append("NEW")
        if delta and delta > 0:
            flags.append("RISING")
        if (delta or 0) >= 5 or (change or 0) >= 50 or (old and not old["score"] and e.score):
            flags.append("BREAKOUT")
        return replace(e, rank_delta=delta, score_change_pct=change, flags=tuple(flags))

    def publish_char_board(self, run_id: int, males: Sequence[ScoredEntry],
                           females: Sequence[ScoredEntry]) -> None:
        with read_write(self.db_path) as con:
            con.execute("BEGIN IMMEDIATE")
            if not con.execute("SELECT 1 FROM ranking_run WHERE run_id=?", (run_id,)).fetchone():
                raise ValueError(f"未知 run_id={run_id}")
            previous = {(r["entity_type"], r["entity_id"]): r for r in con.execute("""
                SELECT entity_type,entity_id,rank,score FROM ranking_entry
                WHERE run_id=? AND entity_type IN ('char_m','char_f')
            """, (run_id,))}
            for kind, entries in (("char_m", males), ("char_f", females)):
                for table in ("ranking_top_video", "ranking_entry"):
                    con.execute(f"DELETE FROM {table} WHERE run_id=? AND entity_type=?", (run_id, kind))
                for e in entries:
                    if e.score > 0:
                        old = previous.get((kind, str(e.char_id))) if e.char_id is not None else None
                        self._write_entry(con, run_id, kind, self._with_delta(e, old))

            if Path(self.db_path).resolve() == CATALOG:
                facts.record_videos(con, run_id)

    @staticmethod
    def _write_entry(con, run_id: int, kind: str, e: ScoredEntry) -> None:
        entity_id = e.anime_id if kind == "anime" else e.char_id
        if entity_id is None:
            raise ValueError("角色榜缺少 char_id")
        con.execute("""
            INSERT INTO ranking_entry(run_id,entity_type,entity_id,anime_id,char_id,ip_id,
                title,rank,score,season_pct,video_count,up_count,rank_delta,score_change_pct,flags_json)
            VALUES(?,?,?,?,?,?,?,?,?,?,?,?,?,?,?)
        """, (run_id, kind, str(entity_id), e.anime_id, e.char_id, e.ip_id, e.title,
              e.rank, e.score, e.season_pct, e.video_count, e.up_count,
              e.rank_delta, e.score_change_pct, _json(e.flags)))
        con.executemany("""
            INSERT INTO ranking_top_video(run_id,entity_type,entity_id,position,bvid,title,
                author,mid,play,pubdate,contribution,contrib_pct) VALUES(?,?,?,?,?,?,?,?,?,?,?,?)
        """, ((run_id, kind, entity_id, i, *astuple(v)) for i, v in enumerate(e.top_videos, 1)))

    def append_ip_heat(self, ip_id: str, heat: int, *, quality: str = "measured",
                       source: str = "bili_v2", batch_id: str | None = None) -> int:
        with read_write(self.db_path) as con:
            table = "heat.ip_heat" if self.db_path.resolve() == CATALOG else "ip_metric_snapshot"
            if table == "heat.ip_heat" and not con.execute("SELECT 1 FROM ip WHERE ip_id=?", (ip_id,)).fetchone():
                raise ValueError("未知 IP")
            return con.execute(f"""
                INSERT INTO {table}(ip_id,captured_at,source,bili_heat,quality,batch_id)
                VALUES(?,?,?,?,?,?)
            """, (ip_id, timeutil.now().isoformat(timespec="microseconds"), source,
                  heat, quality, batch_id)).lastrowid

    def get_latest_ip_heat(self, ip_id: str, max_age_hours: float | None = None) -> dict | None:
        with ranking_inputs(self.db_path) as con:
            table = "heat.ip_heat" if self.db_path.resolve() == CATALOG else "ip_metric_snapshot"
            row = con.execute(f"""
                SELECT * FROM {table} WHERE ip_id=? AND bili_heat IS NOT NULL
                AND quality IN ('measured','confirmed_empty','rule_override')
                ORDER BY julianday(captured_at) DESC, rowid DESC LIMIT 1
            """, (ip_id,)).fetchone()
        if not row:
            return None
        if max_age_hours is not None:
            stamp = timeutil.parse(row["captured_at"])
            if not stamp or timeutil.ts() - stamp.timestamp() > max_age_hours * 3600:
                return None
        return dict(row)

    @staticmethod
    def _aliases(con, kind, key):
        return con.execute("""
            SELECT * FROM alias WHERE entity_type=? AND entity_id=? ORDER BY alias_id
        """, (kind, str(key))).fetchall()

    def list_aliases(self, entity_type, entity_id) -> list[dict]:
        with ranking_inputs(self.db_path) as con:
            return [dict(r) for r in self._aliases(con, entity_type, entity_id)]

    def denied_terms(self, ip_id, anime_id) -> tuple[str, ...]:
        with ranking_inputs(self.db_path) as con:
            return tuple(r[0] for r in con.execute("""
                SELECT term FROM alias WHERE verdict='deny' AND (
                    (entity_type='ip' AND entity_id=?) OR (entity_type='anime' AND entity_id=?))
            """, (ip_id, str(anime_id))))

    @staticmethod
    def _put_alias(con, kind, key, term, origin, verdict, mode, stamp):
        text = unicodedata.normalize("NFKC", term).casefold()
        norm = "".join(c for c in text if not c.isspace() and not unicodedata.category(c).startswith("P"))
        if not norm:
            raise ValueError("别名不能为空")
        con.execute("""
            INSERT INTO alias(entity_type,entity_id,term,term_norm,origin,verdict,match_mode,updated_at)
            VALUES(?,?,?,?,?,?,?,?)
            ON CONFLICT(entity_type,entity_id,term_norm,verdict) DO UPDATE SET
                term=excluded.term,origin=excluded.origin,match_mode=excluded.match_mode,
                updated_at=excluded.updated_at
            WHERE excluded.origin='manual' OR (alias.origin=excluded.origin AND alias.match_mode=excluded.match_mode)
        """, (kind, str(key), term.strip(), norm, origin, verdict, mode, stamp))

    def save_alias(self, entity_type, entity_id, term, *, origin="manual", verdict="allow",
                   match_mode="exact") -> None:
        with read_write(self.db_path) as con:
            self._put_alias(con, entity_type, entity_id, term, origin, verdict, match_mode, timeutil.iso())

    @classmethod
    def _profile(cls, con, kind, key):
        rows = cls._aliases(con, kind, key)
        if not rows:
            return None
        if kind == "anime":
            owner = con.execute("SELECT * FROM anime WHERE anime_id=?", (key,)).fetchone()
        elif kind == "ip":
            owner = con.execute("SELECT *, NULL AS anime_id, NULL AS bili_season_id FROM ip WHERE ip_id=?",
                                (key,)).fetchone()
        else:
            raise ValueError("AliasProfile 仅适用于番剧和 IP，角色请用 list_aliases")
        if not owner:
            return None
        blocked = tuple(r["term"] for r in rows if r["verdict"] == "deny")
        denied = {normalize(t) for t in blocked}
        allowed = [r for r in rows if r["verdict"] == "allow" and normalize(r["term"]) not in denied]
        primary = next((r for source in ("manual", "bili", "moegirl")
                        for r in allowed if r["origin"] == source), None)
        name = primary["term"] if primary else owner["name_cn"] or owner["name_jp"] or ""
        return AliasProfile(owner["ip_id"], owner["anime_id"], owner["name_jp"] or "", name,
                            primary["origin"] if primary else "db",
                            tuple(r["term"] for r in allowed if r != primary and r["origin"] != "manual"),
                            tuple(r["term"] for r in allowed if r != primary and r["origin"] == "manual"),
                            blocked, owner["bili_season_id"], max(r["updated_at"] or "" for r in rows))

    def get_alias_profile(self, entity_key: str) -> AliasProfile | None:
        kind, key = entity_key.split(":", 1)
        with ranking_inputs(self.db_path) as con:
            return self._profile(con, kind, key)

    def save_alias_profile(self, profile: AliasProfile) -> None:
        with read_write(self.db_path) as con:
            self._save_profile(con, profile, manual=True)

    def save_resolved_profile(self, profile: AliasProfile) -> AliasProfile:
        with read_write(self.db_path) as con:
            con.execute("BEGIN IMMEDIATE")
            old = self._profile(con, "anime", profile.anime_id) or self._profile(con, "ip", profile.ip_id)
            if old:
                ip_terms = self._aliases(con, "ip", profile.ip_id)
                locked = {normalize(s) for s in (*old.manual_aliases, *old.blocked_aliases, old.primary_name)}
                locked.update(normalize(r["term"]) for r in ip_terms
                              if r["origin"] == "manual" or r["verdict"] == "deny")
                if old.primary_source == "manual":
                    profile = replace(profile, primary_name=old.primary_name, primary_source="manual")
                profile = replace(profile, manual_aliases=old.manual_aliases, blocked_aliases=old.blocked_aliases,
                                  auto_aliases=tuple(s for s in profile.auto_aliases if normalize(s) not in locked))
            self._save_profile(con, profile, manual=False)
            return profile

    @classmethod
    def _save_profile(cls, con, p, *, manual):
        kind, key = ("anime", p.anime_id) if p.anime_id is not None else ("ip", p.ip_id)
        # Only replace Bilibili's primary on refresh. A missing suggestion
        # must not remove older aliases or a manually reviewed decision.
        con.execute("""
            DELETE FROM alias WHERE entity_type=? AND entity_id=? AND match_mode='exact'
              AND ((origin='bili' AND verdict='allow')
                   OR (? AND (origin='manual' OR (origin='moegirl' AND verdict='allow'))))
        """, (kind, str(key), manual))
        if p.primary_source in ("bili", "moegirl") or (manual and p.primary_source == "manual"):
            cls._put_alias(con, kind, key, p.primary_name, p.primary_source, "allow", "exact", p.updated_at)
        if manual:
            for term in p.manual_aliases:
                cls._put_alias(con, kind, key, term, "manual", "allow", "exact", p.updated_at)
            for term in p.blocked_aliases:
                cls._put_alias(con, kind, key, term, "manual", "deny", "exact", p.updated_at)
        for term in p.auto_aliases:
            cls._put_alias(con, kind, key, term, "moegirl", "allow", "exact", p.updated_at)
        if p.anime_id is not None and p.bili_season_id is not None:
            con.execute("UPDATE anime SET bili_season_id=? WHERE anime_id=?", (p.bili_season_id, p.anime_id))
