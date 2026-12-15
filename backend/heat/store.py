from __future__ import annotations

import json
import re
import unicodedata
from collections.abc import Sequence
from dataclasses import astuple, replace
from datetime import date
from pathlib import Path

from backend.heat_index.schema import season_key
from backend.lib import db, timeutil

from .models import AliasProfile, AnimeTarget, BoardResult, ScoredEntry, VideoRecord
from .schema import read_only, read_write
from .scoring import derive_search_terms, extract_movie_signals, normalize


def _json(value) -> str:
    return json.dumps(value, ensure_ascii=False, allow_nan=False)


def _decode(row) -> dict:
    return {k.removesuffix("_json"): json.loads(v) if k.endswith("_json") else v
            for k, v in dict(row).items()}


def _date(value) -> str | None:
    try:
        return date.fromisoformat(str(value)[:10]).isoformat()
    except ValueError:
        return None


def _target(row: dict, aliases: list) -> AnimeTarget:
    ip = row["ip_name"] or row["name_cn"] or row["name_jp"] or ""
    title = row["name_cn"] or ip
    kind = row["type"] or ""
    movie = (row["works"] > 1 and (kind.strip().lower() in ("剧场版", "电影", "movie")
                                   or "剧场版" in title or "劇場版" in title
                                   or row.get("ip_order") is None)
             or bool(re.search(r"剧场版\s+\S+", title)))
    blocked = {normalize(r["term"]) for r in aliases if r["verdict"] == "deny"}
    manual, auto = [], []
    for r in aliases:
        term = r["term"]
        if r["verdict"] != "allow" or normalize(term) in blocked:
            continue
        if r["origin"] == "v1_ref" and (not 2 <= len(term) <= 16 or not re.search(r"[一-鿿]", term)
                                        or re.search(r"漫画|轻小说|角色|列表|[ぁ-ヿ가-힣]", term)):
            continue
        (manual if r["origin"] == "manual" else auto).append(term)
    if normalize(ip) not in blocked:
        auto.append(ip)
    primary = next((r["term"] for r in aliases if r["entity_type"] == "anime"
                    and r["origin"] == "bili" and r["verdict"] == "allow"
                    and normalize(r["term"]) not in blocked), title)
    if movie and normalize(primary) != normalize(ip):
        manual.append(primary)
    terms = derive_search_terms(title if movie else primary, ip, auto, manual, movie)
    terms = tuple(s for s in terms if normalize(s) not in blocked)
    return AnimeTarget(row["anime_id"], row["bgm_id"], row["ip_id"], ip, title,
                       row["name_jp"] or row["ip_jp"] or "", kind, _date(row["start_date"]),
                       row["season"] or "", movie, terms,
                       extract_movie_signals(title, ip) if movie else (), row.get("ban_status") or "none")


class HeatStore:
    def __init__(self, db_path=None, index_db=None, *, anime_db=None):
        self.db_path = Path(db_path or anime_db or index_db or db.ANIME_DB)

    def _targets(self, condition: str, args: tuple) -> list[AnimeTarget]:
        with read_only(self.db_path) as con:
            rows = con.execute(f"""
                SELECT a.*, i.name_cn AS ip_name, i.name_jp AS ip_jp,
                       (SELECT count(*) FROM anime x WHERE x.ip_id=a.ip_id) AS works
                FROM anime a JOIN ip i USING(ip_id) WHERE {condition}
                ORDER BY a.start_date IS NULL, a.start_date, a.anime_id
            """, args)
            targets = []
            ip_terms = {}
            for r in rows:
                key = r["ip_id"]
                if key not in ip_terms:
                    ip_terms[key] = self._aliases(con, "ip", key)
                terms = self._aliases(con, "anime", r["anime_id"])
                targets.append(_target(dict(r), terms + ip_terms[key]))
            return targets

    def load_season_targets(self, season: str) -> list[AnimeTarget]:
        return self._targets("a.season=?", (season_key(season),))

    def character_targets(self, season: str) -> list[AnimeTarget]:
        return self._targets("a.season=? OR a.is_ongoing=1", (season_key(season),))

    def season_videos(self, season: str) -> list[VideoRecord]:
        with read_only(self.db_path) as con:
            return [VideoRecord(r["bvid"], r["mid"], r["author"], r["title"],
                                tuple(json.loads(r["tags_json"])), r["pubdate"], r["play"],
                                r["likes"], r["favorites"], r["danmaku"], r["reply"], r["duration"])
                    for r in con.execute("SELECT * FROM video_pool WHERE last_season=?", (season_key(season),))]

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
        with read_only(self.db_path) as con:
            return sorted({day for r in con.execute(
                "SELECT DISTINCT start_date FROM anime WHERE ip_id=? AND start_date IS NOT NULL",
                (ip_id,)) if (day := _date(r[0]))})

    def pending_ips(self, fresh_days: int, ids: set[str] | None = None) -> list[str]:
        with read_only(self.db_path) as con:
            rows = con.execute("""
                SELECT ip_id, max(substr(a.start_date,1,10)) AS last_start
                FROM anime a JOIN ip USING(ip_id)
                WHERE date(a.start_date) IS NOT NULL AND substr(a.start_date,1,10) <= ?
                GROUP BY ip_id ORDER BY last_start DESC, ip_id
            """, (timeutil.today_str(),)).fetchall()
        pending = {r["ip_id"]: r["last_start"] for r in rows if ids is None or r["ip_id"] in ids}
        if fresh_days > 0 and pending:
            cutoff = timeutil.ts() - fresh_days * 86400
            with read_only(self.db_path) as con:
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

    def upsert_videos(self, videos: Sequence[VideoRecord], season: str) -> int:
        now = timeutil.iso()
        with read_write(self.db_path) as con:
            return con.executemany("""
                INSERT INTO video_pool(bvid,mid,author,title,tags_json,pubdate,play,likes,
                    favorites,danmaku,reply,duration,last_season,fetched_at)
                VALUES(?,?,?,?,?,?,?,?,?,?,?,?,?,?)
                ON CONFLICT(bvid) DO UPDATE SET mid=excluded.mid,author=excluded.author,
                    title=excluded.title,tags_json=excluded.tags_json,pubdate=excluded.pubdate,
                    play=excluded.play,likes=excluded.likes,favorites=excluded.favorites,
                    danmaku=excluded.danmaku,reply=excluded.reply,duration=excluded.duration,
                    last_season=excluded.last_season,fetched_at=excluded.fetched_at
            """, ((v.bvid, v.mid, v.author, v.title, _json(v.tags), v.pubdate, v.play, v.like,
                   v.favorites, v.danmaku, v.reply, v.duration, season, now) for v in videos)).rowcount

    def publish_board(self, result: BoardResult) -> int:
        season, period = result.season, result.period_type
        key = season
        if period == "weekly":
            stamp = timeutil.parse(result.as_of)
            if not stamp:
                raise ValueError(result.as_of)
            year, week, _ = stamp.isocalendar()
            key = f"{year}-W{week:02}"
        now = timeutil.iso()
        with read_write(self.db_path) as con:
            con.execute("BEGIN IMMEDIATE")
            previous = {r["entity_id"]: r for r in con.execute("""
                SELECT entity_id,rank,score FROM ranking_entry JOIN ranking_run USING(run_id)
                WHERE season=? AND period_type=? AND is_current=1 AND status<>'draft' AND entity_type='anime'
            """, (season, period))}
            old_run = con.execute("""
                UPDATE ranking_run SET is_current=0 WHERE season=? AND period_type=? AND is_current=1
                RETURNING run_id, status
            """, (season, period)).fetchone()
            run = con.execute("""
                INSERT INTO ranking_run(season,period_type,period_key,as_of,half_days,algorithm_version,
                                        baseline_json,stats_json,created_at) VALUES(?,?,?,?,?,?,?,?,?)
            """, (season, period, key, result.as_of, result.half_days, result.algorithm_version,
                  _json(result.baseline), _json(result.stats), now)).lastrowid
            if period == "seasonal" and old_run and old_run["status"] != "draft":
                # 本引擎只重算番榜，季榜换版时保留同季角色与证据。
                con.execute("""
                    INSERT INTO ranking_entry(run_id,entity_type,entity_id,anime_id,char_id,ip_id,
                        title,rank,score,season_pct,video_count,up_count,rank_delta,score_change_pct,flags_json)
                    SELECT ?,entity_type,entity_id,anime_id,char_id,ip_id,title,rank,score,season_pct,
                           video_count,up_count,rank_delta,score_change_pct,flags_json
                    FROM ranking_entry WHERE run_id=? AND entity_type IN ('char_m','char_f')
                """, (run, old_run["run_id"]))
                con.execute("""
                    INSERT INTO ranking_top_video(run_id,entity_type,entity_id,position,bvid,title,
                        author,mid,play,pubdate,contribution,contrib_pct)
                    SELECT ?,entity_type,entity_id,position,bvid,title,author,mid,play,pubdate,contribution,contrib_pct
                    FROM ranking_top_video WHERE run_id=? AND entity_type IN ('char_m','char_f')
                """, (run, old_run["run_id"]))
            for e in result.entries:
                old = previous.get(str(e.anime_id))
                delta = old["rank"] - e.rank if old else None
                change = (e.score / old["score"] - 1) * 100 if old and old["score"] else None
                flags = [f for f in e.flags if f not in {"NEW", "RISING", "BREAKOUT"}]
                if not old:
                    flags.append("NEW")
                if delta and delta > 0:
                    flags.append("RISING")
                if (delta or 0) >= 5 or (change or 0) >= 50 or (old and not old["score"] and e.score):
                    flags.append("BREAKOUT")
                con.execute("""
                    INSERT INTO ranking_entry(run_id,entity_id,anime_id,ip_id,title,rank,score,season_pct,
                        video_count,up_count,rank_delta,score_change_pct,flags_json)
                    VALUES(?,?,?,?,?,?,?,?,?,?,?,?,?)
                """, (run, str(e.anime_id), e.anime_id, e.ip_id, e.title, e.rank, e.score, e.season_pct,
                      e.video_count, e.up_count, delta, change, _json(flags)))
                con.executemany("""
                    INSERT INTO ranking_top_video(run_id,entity_id,position,bvid,title,author,mid,
                        play,pubdate,contribution,contrib_pct) VALUES(?,?,?,?,?,?,?,?,?,?,?)
                """, ((run, e.anime_id, i, *astuple(v)) for i, v in enumerate(e.top_videos, 1)))
            return run

    def publish_char_board(self, run_id: int, males: Sequence[ScoredEntry],
                           females: Sequence[ScoredEntry]) -> None:
        with read_write(self.db_path) as con:
            con.execute("BEGIN IMMEDIATE")
            if not con.execute("SELECT 1 FROM ranking_run WHERE run_id=?", (run_id,)).fetchone():
                raise ValueError(f"未知 run_id={run_id}")
            for kind, entries in (("char_m", males), ("char_f", females)):
                for table in ("ranking_top_video", "ranking_entry"):
                    con.execute(f"DELETE FROM {table} WHERE run_id=? AND entity_type=?", (run_id, kind))
                for e in entries:
                    if e.char_id is None:
                        raise ValueError("角色榜缺少 char_id")
                    con.execute("""
                        INSERT INTO ranking_entry(run_id,entity_type,entity_id,anime_id,char_id,ip_id,
                            title,rank,score,season_pct,video_count,up_count,rank_delta,score_change_pct,flags_json)
                        VALUES(?,?,?,?,?,?,?,?,?,?,?,?,?,?,?)
                    """, (run_id, kind, str(e.char_id), e.anime_id, e.char_id, e.ip_id, e.title,
                          e.rank, e.score, e.season_pct, e.video_count, e.up_count,
                          e.rank_delta, e.score_change_pct, _json(e.flags)))
                    con.executemany("""
                        INSERT INTO ranking_top_video(run_id,entity_type,entity_id,position,bvid,title,
                            author,mid,play,pubdate,contribution,contrib_pct) VALUES(?,?,?,?,?,?,?,?,?,?,?,?)
                    """, ((run_id, kind, e.char_id, i, *astuple(v)) for i, v in enumerate(e.top_videos, 1)))

    def append_ip_heat(self, ip_id: str, heat: int, *, quality: str = "measured",
                       source: str = "bili_v2", batch_id: str | None = None) -> int:
        with read_write(self.db_path) as con:
            return con.execute("""
                INSERT INTO ip_metric_snapshot(ip_id,captured_at,source,bili_heat,quality,batch_id)
                VALUES(?,?,?,?,?,?)
            """, (ip_id, timeutil.now().isoformat(timespec="microseconds"), source,
                  heat, quality, batch_id)).lastrowid

    def get_latest_ip_heat(self, ip_id: str, max_age_hours: float | None = None) -> dict | None:
        with read_only(self.db_path) as con:
            row = con.execute("""
                SELECT * FROM ip_metric_snapshot WHERE ip_id=? AND bili_heat IS NOT NULL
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

    def get_board(self, season: str, period_type: str = "seasonal", limit: int = 50) -> dict | None:
        with read_only(self.db_path) as con:
            row = con.execute("SELECT * FROM ranking_run WHERE season=? AND period_type=? "
                              "AND is_current=1 AND status<>'draft'",
                              (season_key(season), period_type)).fetchone()
            if not row:
                return None
            board = _decode(row)
            entries = {r["entity_id"]: dict(_decode(r), top_videos=[])
                       for r in con.execute("""
                           SELECT e.*, a.bgm_id FROM ranking_entry e LEFT JOIN anime a USING(anime_id)
                           WHERE run_id=? AND entity_type='anime'
                           ORDER BY rank LIMIT ?
                       """, (row["run_id"], max(0, limit)))}
            for v in con.execute("""
                SELECT * FROM ranking_top_video WHERE run_id=? AND entity_type='anime'
                ORDER BY entity_id,position
            """, (row["run_id"],)):
                if str(v["entity_id"]) in entries:
                    entries[str(v["entity_id"])]["top_videos"].append(dict(v))
            return dict(board, entries=list(entries.values()))

    def list_weekly_runs(self, season: str | None = None, limit: int = 20) -> list[dict]:
        with read_only(self.db_path) as con:
            return [_decode(r) for r in con.execute("""
                SELECT * FROM ranking_run WHERE period_type='weekly' AND status<>'draft' AND (? IS NULL OR season=?)
                ORDER BY as_of DESC,run_id DESC LIMIT ?
            """, (season, season_key(season) if season else None, max(0, limit)))]

    @staticmethod
    def _aliases(con, kind, key):
        return con.execute("""
            SELECT * FROM alias WHERE entity_type=? AND entity_id=? ORDER BY alias_id
        """, (kind, str(key))).fetchall()

    def list_aliases(self, entity_type, entity_id) -> list[dict]:
        with read_only(self.db_path) as con:
            return [dict(r) for r in self._aliases(con, entity_type, entity_id)]

    def denied_terms(self, ip_id, anime_id) -> tuple[str, ...]:
        with read_only(self.db_path) as con:
            return tuple(r[0] for r in con.execute("""
                SELECT term FROM alias WHERE verdict='deny' AND (
                    (entity_type='ip' AND entity_id=?) OR (entity_type='anime' AND entity_id=?))
            """, (ip_id, str(anime_id))))

    @staticmethod
    def _put_alias(con, kind, key, term, origin, verdict, mode, stamp):
        # 与 migrate_to_v2.copy_aliases 的 term_norm 规则一致。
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
        with read_only(self.db_path) as con:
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
        # 自动刷新只替换解析器拥有的精确匹配词，保留其它来源、匹配模式和人工否决。
        con.execute("""
            DELETE FROM alias WHERE entity_type=? AND entity_id=? AND match_mode='exact'
              AND ((origin IN ('bili','moegirl') AND verdict='allow') OR (? AND origin='manual'))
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
