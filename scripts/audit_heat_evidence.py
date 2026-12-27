"""只读核查已发布榜单及投稿证据。仅留存前几条，无法重建采样池或重新打分。"""
from __future__ import annotations

import json
import math
from collections import Counter, defaultdict
from itertools import groupby

from anidb import open_catalog
from backend.heat.character import SELF_TITLED_COEFFICIENTS


def _close(a, b):
    if a is None or b is None:
        return a is b
    return math.isclose(a, b, rel_tol=1e-9, abs_tol=1e-9)


def _check_videos(row, videos, cutoff):
    score, n, ups = row["score"], row["video_count"], row["up_count"]
    if not math.isfinite(score) or score < 0:
        yield "invalid_score"
    if not 0 <= ups <= n or (n and not ups):
        yield "invalid_counts"
    if len(videos) != (min(3, n) if score > 0 else 0):
        yield "unexpected_retention"
    if not videos:
        return
    if len({v["bvid"] for v in videos}) != len(videos):
        yield "duplicate_bvid"
    groups = {v["mid"] or v["bvid"] for v in videos}
    if not len(groups) <= ups <= len(groups) + n - len(videos):
        yield "uploader_count"
    previous = math.inf
    for pos, v in enumerate(videos, 1):
        value, share = v["contribution"], v["contrib_pct"]
        if not v["bvid"].strip() or not 0 < v["pubdate"] <= cutoff or v["play"] <= 0:
            yield "video_metadata"
        if v["position"] != pos or value > previous:
            yield "contribution_order"
        previous = value
        if (not math.isfinite(value) or value <= 0 or not 0 < share <= 1 + 1e-9
                or score <= 0 or not _close(share, value / score)):
            yield "share_denominator"
    total = sum(v["contrib_pct"] for v in videos)
    if total > 1 + 1e-9 or (len(videos) == n and not _close(total, 1)):
        yield "share_sum"


def _weekly_tail(clips, cutoff):
    # 同一 BV 可关联多部番剧或角色。分别按关联、唯一 BV、榜单条目统计。
    videos = [v for group in clips.values() for v in group]
    tail = dict(retained=len(videos), unique_bvids=len({v["bvid"] for v in videos}))
    for days in (7, 14):
        older = [v for v in videos if cutoff - v["pubdate"] > days * 86400]
        tail[f"over_{days}_days"] = dict(
            retained=len(older), unique_bvids=len({v["bvid"] for v in older}),
            entries=len({(v["entity_type"], v["entity_id"]) for v in older}),
            leading=sum(v["position"] == 1 for v in older))
    return tail


def _weekly_comparison(con, run, rows):
    # 对照 ID 未落库。只用该次发布前已写入的同季周榜推断，不能使用后来补跑的批次。
    base = con.execute("""
        SELECT run_id, as_of, algorithm_version FROM ranking_run
        WHERE season=? AND period_type='weekly' AND status<>'draft' AND run_id<?
          AND julianday(as_of)<=julianday(?)
        ORDER BY (julianday(as_of)<=julianday(?)-0.5) DESC, julianday(as_of) DESC, run_id DESC
        LIMIT 1
    """, (run["season"], run["run_id"], run["as_of"], run["as_of"])).fetchone()
    if not base:
        return None
    old = {(e["entity_type"], e["entity_id"]): e for e in con.execute(
        "SELECT entity_type,entity_id,rank,score FROM ranking_entry WHERE run_id=?", (base["run_id"],))}
    unmatched, mismatches = 0, []
    for e in rows:
        if "SENSITIVE" in json.loads(e["flags_json"]):
            continue
        key = e["entity_type"], e["entity_id"]
        prior = old.get(key)
        if prior is None:
            unmatched += 1
        delta = prior["rank"] - e["rank"] if prior else None
        pct = 100 * (e["score"] - prior["score"]) / prior["score"] if prior and prior["score"] else None
        if delta != e["rank_delta"] or not _close(pct, e["score_change_pct"]):
            mismatches.append(key)
    return dict(candidate=dict(base), unmatched=unmatched, mismatches=mismatches)


def audit(con):
    """检查每个非草稿批次，分别汇总页面可见各季榜与已归档版本。"""
    totals = defaultdict(Counter)
    batches, issues, warnings = [], [], []
    for run in con.execute("""
        SELECT run_id, season, period_type, is_current, algorithm_version, half_days,
               as_of, created_at, CAST(strftime('%s',as_of) AS INTEGER) AS cutoff
        FROM ranking_run WHERE status<>'draft' ORDER BY run_id
    """):
        rid, period = run["run_id"], run["period_type"]
        rows = con.execute("""
            SELECT * FROM ranking_entry WHERE run_id=? ORDER BY entity_type,rank
        """, (rid,)).fetchall()
        if not rows:
            issues.append(dict(run_id=rid, errors=["empty_run"]))
        batch = dict(run)
        cutoff = batch.pop("cutoff")
        if cutoff is None or not math.isfinite(run["half_days"]) or run["half_days"] <= 0:
            issues.append(dict(run_id=rid, errors=["invalid_time_window"]))
            continue
        if run["is_current"] and period == "weekly":
            comparison = _weekly_comparison(con, run, rows)
            batch["weekly_comparison"] = comparison
            if comparison and comparison["mismatches"]:
                warnings.append(dict(run_id=rid, reason="weekly_comparison_not_reproduced",
                                     count=len(comparison["mismatches"])))

        clips = defaultdict(list)
        for v in con.execute("SELECT * FROM ranking_top_video WHERE run_id=? ORDER BY position", (rid,)):
            clips[v["entity_type"], str(v["entity_id"])].append(v)
        if period == "weekly":
            batch["weekly_tail"] = _weekly_tail(clips, cutoff)
        anime = {e["anime_id"]: e["score"] for e in rows if e["entity_type"] == "anime"}
        scope = "current" if run["is_current"] else "archived"
        batch["entries"] = len(rows)
        batches.append(batch)
        for kind, group in groupby(rows, key=lambda e: e["entity_type"]):
            counts = totals[f"{scope}/{period}/{kind}"]
            counts["boards"] += 1
            previous = math.inf
            for rank, row in enumerate(group, 1):
                key = kind, row["entity_id"]
                videos = clips.pop(key, [])
                score, n = row["score"], row["video_count"]
                errors = set(_check_videos(row, videos, cutoff))
                if rank != row["rank"] or score > previous:
                    errors.add("rank_order")
                previous = score
                if score and not n:
                    coeff = SELF_TITLED_COEFFICIENTS.get(row["char_id"])
                    source = anime.get(row["anime_id"])
                    if (kind != "anime" and run["algorithm_version"] == "heat-v4" and coeff
                            and source is not None and _close(source * coeff, score)):
                        counts["derived"] += 1
                    else:
                        counts["unverified_no_samples"] += 1
                        warnings.append(dict(run_id=rid, entity=key, reason="unverified_no_samples"))
                elif not score:
                    counts["zero_with_samples" if n else "empty"] += 1
                elif not videos:
                    counts["missing"] += 1
                else:
                    counts["partial" if n > len(videos) else "complete"] += 1
                counts["entries"] += 1
                counts["retained"] += len(videos)
                counts["older_than_half_days"] += sum(
                    cutoff - v["pubdate"] > run["half_days"] * 86400 for v in videos)
                if errors:
                    issues.append(dict(run_id=rid, entity=key, errors=sorted(errors)))
        for key in clips:
            issues.append(dict(run_id=rid, entity=key, errors=["orphan_video"]))
    if not batches:
        issues.append(dict(errors=["no_published_runs"]))
    return dict(totals=dict(totals), batches=batches, issues=issues, warnings=warnings)


def main():
    with open_catalog(heat=True) as con:
        con.execute("BEGIN")
        report = audit(con)
    print(json.dumps(report, ensure_ascii=False, indent=2, allow_nan=False))
    return int(bool(report["issues"]))


if __name__ == "__main__":
    raise SystemExit(main())
