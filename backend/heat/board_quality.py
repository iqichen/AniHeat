"""面向首页的计分验收。只拒绝可证明的结构错误，集中度仅供复核。"""
from collections.abc import Mapping, Sequence
from math import fsum, isclose, isfinite

from .character import RANKING_IDENTITIES, SELF_TITLED_COEFFICIENTS, CharacterRoster
from .models import ScoredEntry

# StagePage 对男女角色和番剧各展示 10 名，前三名另有展台。
STAGE_SIZE = 10
PODIUM_SIZE = 3
Query = tuple[str, str, int]


def stage_queries(boards: Sequence[Sequence[ScoredEntry]], queries: Mapping[int, str],
                  searched: set[Query]) -> list[Query]:
    """只补已有规范查询词、尚未检索的独立计分角色。同词合并，不递归追榜。"""
    plan = {}
    for board in boards:
        for entry in board[:STAGE_SIZE]:
            if not entry.char_id or not entry.video_count or entry.score <= 0:
                continue
            # 上榜后仍补齐本季可检索的另一身份，避免主名挤掉原搜索入口。
            ids = [entry.char_id] + [alt for alt, main in RANKING_IDENTITIES.items()
                                     if main == entry.char_id]
            for cid in ids:
                term = queries.get(cid)
                if not term:
                    continue
                query = term, "click", 1
                if query not in searched:
                    plan.setdefault(query, None)
    return list(plan)


def board_quality(rows: Sequence[ScoredEntry], *, kind: str, eval_ts: int,
                  roster: CharacterRoster | None = None, work_ips: Mapping[int, str] | None = None,
                  anime_scores: Mapping[int, float] | None = None) -> dict:
    """检查引擎新生成的完整榜，不依据前几条留存证据推算删稿名次。"""
    seen = set()
    winning_ips = set()
    previous = float("inf")
    alerts = []
    for rank, entry in enumerate(rows, 1):
        key = entry.anime_id if kind == "anime" else entry.char_id

        def invalid(message):
            raise ValueError(f"{kind} #{rank} id={key}：{message}")

        if not key or key in seen:
            invalid("实体编号缺失或重复")
        seen.add(key)
        if kind == "anime":
            if work_ips is not None and work_ips.get(key) != entry.ip_id:
                invalid("番剧与当季作品名录不符")
            if entry.score > 0:
                if entry.ip_id in winning_ips:
                    invalid("同一 IP 出现多个正分版本")
                winning_ips.add(entry.ip_id)
        if roster is not None and kind != "anime":
            # 当季候选已包含同系列扩展和明确出演的跨 IP 联动，不能只比角色原属 IP。
            if ((entry.anime_id, key) not in roster.terms
                    or roster.targets[entry.anime_id].ip_id != entry.ip_id
                    or roster.people[key]["gender"] != {"male": "M", "female": "F"}[kind]):
                invalid("角色归属与本次计分名录不符")
        if rank != entry.rank or not isfinite(entry.score) or not 0 <= entry.score <= previous:
            invalid("名次或得分顺序异常")
        previous = entry.score
        count, ups, clips = entry.video_count, entry.up_count, entry.top_videos
        if not 0 <= ups <= count or bool(count) != bool(ups):
            invalid("投稿数与 UP 数不一致")
        derived = kind != "anime" and key in SELF_TITLED_COEFFICIENTS and not count and entry.score > 0
        if derived and anime_scores is not None:
            expected = anime_scores.get(entry.anime_id, 0) * SELF_TITLED_COEFFICIENTS[key]
            if not isclose(entry.score, expected, rel_tol=1e-9):
                invalid("同名角色折算与番剧得分不符")
        if entry.score > 0 and not (clips or derived):
            invalid("存在热度但没有投稿或折算依据")
        if len(clips) > count or len({v.bvid for v in clips}) != len(clips):
            invalid("明细重复或多于收录投稿")
        last = float("inf")
        for clip in clips:
            if not clip.bvid or not 0 < clip.pubdate <= eval_ts or clip.play <= 0:
                invalid("无效投稿或超过计分截止")
            if (not 0 < clip.contribution <= entry.score * (1 + 1e-9)
                    or clip.contribution > last
                    or not isclose(clip.contrib_pct, clip.contribution / entry.score,
                                   rel_tol=1e-8, abs_tol=1e-10)):
                invalid("贡献与实际总热度不符")
            last = clip.contribution
        total = fsum(v.contrib_pct for v in clips)
        if total > 1 + 1e-8 or (clips and len(clips) == count and not isclose(total, 1, abs_tol=1e-8)):
            invalid("留存贡献总和异常")
        if rank > STAGE_SIZE:
            continue
        notes = []
        if derived:
            notes.append("derived")
        elif not entry.score:
            notes.append("no_score")
        if ups == 1:
            notes.append("single_up")
        if clips and clips[0].contrib_pct >= .5:
            notes.append("majority_video")
        if notes:
            alerts.append(dict(rank=rank, id=key, notes=notes, first_bv=clips[0].bvid if clips else None))
    return dict(rows=len(rows), review=alerts,
                gaps={str(k): rows[k-1].score - rows[k].score
                      for k in (PODIUM_SIZE, STAGE_SIZE) if len(rows) > k})
