"""B站热度（详情页现查、全库批量 heat_all 共用），算法和热度榜（往季规则）同一套：
- 库里的番按 IP 算一个值（ip.bili_heat，各季共用）：时间窗从这个 IP 最早一部开播日 0 点到现在，不设 120 天上限；
  番剧系数用这个 IP 已开播的最新一季的目录行。缓存键 ip_id。
- 库外的番（没有 IP）照旧按名字：时间窗（上海时间）从开播日 0 点起：config.HEAT_WINDOW_FROM（2025-01-01）及以后开播的到第 HISTORY_DAYS（120）天
  23:59:59（还没满 120 天的到现在）；更早开播的到现在。
- 搜索词 = IP 中文名和别名（ip.name_cn / aliases，不含日文名；番名只用来展示）；库外的番用清洗后的输入名；
  初筛每个词首页；精排只把胜出词再翻 ANIME_SEARCH_PAGES 页，其他词用初筛那一页（rank_anime.fast_eval_anime / process_single_anime）。
- 有效视频：番剧系数（tag/标题含番名或别名、命中库里主角配角名）、同季多番均分（同季番 = animedb.catalog_sync.peer_rows
  里默认勾选的）、爆款封顶、前 HEAT_SUM_MAX 条相加（scoring.score_anime_vid_dict）。
- 往季规则：不衰减（单条乘 HISTORY_HEAT_BASE），按播放量排序搜索。遇到空包整次作废（BILI_API_BLOCKED），不写半截结果。
同一 IP（ip_id + 首播日）/ 库外同一部番（清洗名 + 开播日）一天内再查直接返回上次结果（只存内存，不落盘）。
可以和排行榜计算同时跑（共用 B站限速），自己建一个私有 RankRun，不碰排行那一轮。
所有用户共用一个队列：上一个算完至少隔 COOLDOWN_SEC 秒才开始下一个。
"""
from __future__ import annotations

import asyncio
import concurrent.futures
import copy
import datetime
import threading
import time

from backend.lib import timeutil

from backend.lib import bili
from backend.rank import cast
from backend.lib import common
from backend.lib import config
from backend.rank import rank_anime
from backend.rank import scoring
from backend.lib import node_pool
from backend.animedb import catalog_sync
from backend.rank.run_state import RankRun
from backend.rank.season import SeasonContext

COOLDOWN_SEC = 1.0
CACHE_TTL_SEC = 24 * 60 * 60
MAX_WAITING = 30           # 排队超过这么多就直接拒绝
WAIT_TIMEOUT_SEC = 90      # 单个请求最长等这么久（排队 + 计算）；短于 Cloudflare 的 100 秒。超时后后台照样算完写库


class QueueFull(Exception):
    pass


_queue_cv = threading.Condition()
_waiting = 0
_busy = False
_last_done = 0.0
_cache: dict[tuple[str, str], tuple[float, dict]] = {}   # 只在内存里（重启就清空）；库里的番以 ip.bili_heat 为准


def parse_start(start: str) -> datetime.date:
    try:
        day = datetime.date.fromisoformat(str(start).strip()[:10])
    except ValueError:
        raise ValueError("开播日期格式应为 YYYY-MM-DD")
    if day > timeutil.today():
        raise ValueError("还没开播，没有热度")
    return day


def heat_window(day: datetime.date, now: float | None = None, capped: bool = True) -> tuple[int, int]:
    """投稿时间窗 (起, 止) 时间戳。capped=False（IP 热度）：开播到现在。规则见文件头。"""
    now = time.time() if now is None else now
    begin = int(timeutil.day_start(day).timestamp())
    end = int(now)
    if capped and day.isoformat() >= config.HEAT_WINDOW_FROM:
        last = day + datetime.timedelta(days=int(config.HISTORY_DAYS))
        end = min(end, int(timeutil.day_end(last).timestamp()))
    return begin, max(end, begin)


def window_end(day: datetime.date) -> str:
    """时间窗已经截止时返回截止日（YYYY-MM-DD），还在算到现在的返回空串。给前端显示「X 至 Y」用。"""
    if day.isoformat() < config.HEAT_WINDOW_FROM:
        return ""
    last = day + datetime.timedelta(days=int(config.HISTORY_DAYS))
    return last.isoformat() if last < timeutil.today() else ""


def _season_of(day: datetime.date) -> tuple[int, int]:
    """没有库里季度时按开播月归档期：12–2 月→1 月档、3–5→4、6–8→7、9–11→10（Bangumi 开播月比档期标签早一个月）。"""
    if day.month == 12:
        return day.year + 1, 1
    return day.year, (day.month // 3) * 3 + 1


def _catalog_for(name: str, day: datetime.date, bgm_id: int | None) -> tuple[str, list[dict], set[str], tuple[int, int]]:
    """(目标番名, 同季目录行, 参与计算的番, 季度)。目标番一定在里面；库里没有就按番名造一行（没有角色、没有别名）。"""
    season = catalog_sync.season_of_bgm(bgm_id) or _season_of(day)
    rows = copy.deepcopy(catalog_sync.peer_rows(season))
    target = next((r for r in rows if bgm_id and r.get("bangumi_id") == bgm_id), None)
    if target is None and bgm_id:
        target = next((r for r in catalog_sync.peer_rows_by_bgm(bgm_id)), None)
        if target is not None:
            rows.append(target)
    if target is None:
        target = {"title_cn": name, "title_jp": "", "bangumi_id": None, "kind": "tv",
                  "start_date": day.isoformat(), "bangumi_rating_total": 0, "bangumi_rating": 0.0}
        rows = [r for r in rows if (r.get("title_cn") or r.get("title_jp")) != name] + [target]
    if not target.get("start_date"):   # 库里还没定开播日：用这次传进来的，不然装配目录时会被跳过
        target["start_date"] = day.isoformat()
    title = target.get("title_cn") or target.get("title_jp") or name
    included = {r.get("title_cn") or r.get("title_jp") for r in rows if common.default_anime_counted(r, rows)}
    included.add(title)
    return title, rows, included, season


async def _compute(name: str, day: datetime.date, bgm_id: int | None = None, ip: dict | None = None,
                   priority: int = node_pool.PRIO_DETAIL) -> dict:
    """和热度榜往季规则同一套算。ip 给了就是 IP 热度：day = IP 首播日、bgm_id = 代表季，不设上限。"""
    now = time.time()
    begin, end = heat_window(day, now, capped=ip is None)
    title, rows, included, season_key = _catalog_for(name, day, bgm_id)
    season = SeasonContext(season_key[0], season_key[1], True, now)   # 往季规则：不衰减、按播放量
    common_names = common.attach_common_names(rows)
    catalog, anime_keys = cast.load_anime_catalog(rows, included, common_names)
    data = catalog[title]
    if not bgm_id:   # 库外的番：只用输入的名字（清洗后）搜
        data["search_name"] = keyword_of(name)
    data["search_bounds"] = (begin, end)
    run = RankRun(season=season, rows=rows, included=included, common_names=common_names)
    run.anime_keys = anime_keys
    run.fetcher = bili.BiliBiliFetcher(run, concurrency_limit=config.SEARCH_CONCURRENCY)
    token = bili._abort_on_empty.set(True)
    prio_tok = node_pool.bili_priority.set(priority)   # 详情页单查优先级 1；全库批量（compute_ip_now）3
    try:
        await rank_anime.fast_eval_anime(run, title, data)
        _, vid_dict = await rank_anime.process_single_anime(run, title, data)
    except bili.EmptyPacketAbort as exc:
        raise RuntimeError(f"BILI_API_BLOCKED B站返回了空包（风控），请稍后再试｜{exc}") from exc
    finally:
        bili._abort_on_empty.reset(token)
        node_pool.bili_priority.reset(prio_tok)
    heat = scoring.score_anime_vid_dict(run, title, vid_dict)
    return {
        "keyword": " / ".join([data["search_name"], *data["aliases"]]),
        "heat": int(heat),
        "videos": sum(1 for _, c in vid_dict.values() if c > 0),
        "pages": run.stats.get("requests", 0),
        "start": day.isoformat(),
        "until": timeutil.iso(timeutil.from_ts(end)),
        "window_end": "" if ip else window_end(day),
        **({"scope": "ip", "ip_id": ip["ip_id"], "ip_name": ip["ip_name"]} if ip else {"scope": "anime"}),
    }


def keyword_of(name: str) -> str:
    """清洗后的搜索词：只用这一个词搜。"""
    raw = str(name or "").strip()
    if not raw or len(raw) > 80:
        raise ValueError("请输入番名")
    keyword = common.clean_anime_title(raw) or raw
    return common.strip_search_marks(keyword) or keyword


def compute_ip_now(ip: dict, loop: asyncio.AbstractEventLoop) -> dict:
    """不排队、不读写一天缓存，直接算一个 IP（ip = catalog_sync.ip_heat_target）。给全库批量用（animedb/heat_all.py）。"""
    return loop.run_until_complete(_compute(ip["ip_name"], parse_start(ip["first_start"]), ip["rep_bgm_id"], ip, priority=node_pool.PRIO_OTHER))


def lookup(name: str, start: str, loop: asyncio.AbstractEventLoop, cooldown: float = COOLDOWN_SEC,
           bgm_id: int | None = None) -> dict:
    """阻塞到算完。排队、冷却都在这里。网页查询用默认 1 秒间隔。"""
    global _waiting, _busy
    raw = str(name or "").strip()
    ip = catalog_sync.ip_heat_target(bgm_id) if bgm_id else None
    if ip:   # 库里的番：按 IP 算，缓存键 ip_id
        day, calc_bgm = parse_start(ip["first_start"]), ip["rep_bgm_id"]
        key = (f"ip:{ip['ip_id']}", day.isoformat())
    else:
        day, calc_bgm = parse_start(start), bgm_id
        key = (f"bgm:{bgm_id}" if bgm_id else common.match_key(keyword_of(raw)), day.isoformat())

    hit = _cache.get(key)
    if hit and time.time() - hit[0] < CACHE_TTL_SEC:
        return {**hit[1], "name": raw, "cached": True}

    deadline = time.time() + WAIT_TIMEOUT_SEC
    with _queue_cv:
        if _waiting >= MAX_WAITING:
            raise QueueFull("查询的人太多了，请稍后再试")
        _waiting += 1
        try:
            while True:
                wait_left = _last_done + cooldown - time.time()
                if not _busy and wait_left <= 0:
                    break
                if time.time() > deadline:
                    raise TimeoutError("排队超时，请稍后再试")
                _queue_cv.wait(timeout=max(wait_left, 0.05) if not _busy else 1.0)
            _busy = True
        finally:
            _waiting -= 1
    hit = _cache.get(key)   # 排队期间别人可能已经算过同一部
    if hit and time.time() - hit[0] < CACHE_TTL_SEC:
        _release()
        return {**hit[1], "name": raw, "cached": True}
    try:
        fut = asyncio.run_coroutine_threadsafe(_compute(raw, day, calc_bgm, ip), loop)
    except BaseException:
        _release()
        raise
    stored = threading.Event()

    def _finish(f) -> None:
        """算完（不管网页请求还在不在等）：IP 写回库、存内存缓存，再放下一个。超时的请求，结果也不丢。"""
        try:
            if f.cancelled() or f.exception() is not None:
                return
            result = dict(f.result())
            if result.get("ip_id"):
                try:   # 整季封禁的 IP 写成 0，否则写实测；0 也写，和下次读库一致
                    result["heat"] = catalog_sync.record_ip_heat(result["ip_id"], int(result["heat"]))
                except Exception as exc:   # noqa: BLE001
                    print(f"[热度查询] 写回库失败 {result.get('ip_id')}：{exc}", flush=True)
            _cache[key] = (time.time(), result)
            now = time.time()
            for k in [k for k, (ts, _) in _cache.items() if now - ts >= CACHE_TTL_SEC]:
                _cache.pop(k, None)
        finally:
            stored.set()
            _release()

    fut.add_done_callback(_finish)
    try:
        fut.result(timeout=max(deadline - time.time(), 30))
    except concurrent.futures.TimeoutError:
        raise TimeoutError("计算超时，后台还在算，过一两分钟再打开就有了") from None
    stored.wait(30)
    hit = _cache.get(key)
    return {**(hit[1] if hit else fut.result()), "name": raw, "cached": False}


def _release() -> None:
    global _busy, _last_done
    with _queue_cv:
        _busy = False
        _last_done = time.time()
        _queue_cv.notify_all()
