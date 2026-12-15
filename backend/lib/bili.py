"""B站搜索：限速、请求、分页、空包判断。

季度（年、档期月、往季与否、这一轮的"现在"）由调用方的 SeasonContext 给；
页缓存、空包记录等写进这一轮的 RankRun。模块里只有共享的限速器，没有季度全局变量。
"""
from __future__ import annotations

import functools
import asyncio
import time
import os
import json
import contextvars
import threading
import datetime
import sys

from backend.lib import timeutil

from typing import TYPE_CHECKING, Protocol

from backend.lib import common
from backend.lib import config
from backend.lib import node_pool
from backend.lib.common import clean_html, match_key
from backend.lib.config import (
    PAGE_HEAT_GAIN_STOP,
    SEARCH_CONCURRENCY,
)


def _install_slim_bilibili_api() -> None:
    """只挂搜索需要的子模块，不跑 bilibili_api 整包导入。"""
    import importlib.util
    import types

    loaded = sys.modules.get("bilibili_api")
    if loaded is not None and getattr(loaded, "BILIBILI_API_VERSION", None):
        return
    spec = importlib.util.find_spec("bilibili_api")
    if spec is None or spec.submodule_search_locations is None:
        return
    pkg = types.ModuleType("bilibili_api")
    pkg.__path__ = list(spec.submodule_search_locations)
    pkg.__file__ = spec.origin
    pkg.__package__ = "bilibili_api"
    pkg.__spec__ = spec
    sys.modules["bilibili_api"] = pkg


_install_slim_bilibili_api()

from bilibili_api.utils.network import Api, Credential, get_registered_clients, register_client

from bilibili_api.clients.AioHTTPClient import AioHTTPClient
from bilibili_api.utils.network import select_client

if "aiohttp" not in get_registered_clients():
    register_client("aiohttp", AioHTTPClient)

# ===== 出口节点：每个请求从节点池（backend/lib/node_pool.py）分一个节点，按 current_proxy 走对应代理。


class RoutedAioHTTPClient(AioHTTPClient):
    """每个请求按当前协程的节点走：代理（current_proxy）、自己的 cookie 会话和 UA（current_ident）。
    同一个事件循环里多个节点并发也不串。会话在 super().request 第一个 await 之前就取好了，所以并发换会话是安全的。"""

    _sessions: dict = {}

    async def request(self, *args, **kwargs):
        self._AioHTTPClient__use_args = True
        self._AioHTTPClient__args["proxy"] = node_pool.current_proxy.get()
        ident = current_ident.get()
        if ident is not None:
            orig = self._AioHTTPClient__session
            if orig is not None and not orig.closed and orig not in self._sessions.values():
                await orig.close()   # 库自己建的那个会话不用了，先关掉，免得报 Unclosed client session
            key = (ident["name"], ident.get("buvid3"))   # 换了身份就用新会话（cookie 不串）
            sess = self._sessions.get(key)
            if sess is None or sess.closed:
                import aiohttp
                for old_key in [k for k in self._sessions if k[0] == ident["name"]]:
                    stale = self._sessions.pop(old_key)   # 旧身份的会话：等在途请求走完再关
                    asyncio.get_running_loop().call_later(node_pool.REQUEST_TIMEOUT + 5,
                                                          lambda s=stale: asyncio.ensure_future(s.close()))
                sess = aiohttp.ClientSession(trust_env=False, connector=aiohttp.TCPConnector())
                self._sessions[key] = sess
            self._AioHTTPClient__session = sess
            headers = dict(kwargs.get("headers") or {})
            headers["User-Agent"] = ident["ua"]
            kwargs["headers"] = headers
        return await super().request(*args, **kwargs)


# ===== 每个节点自己的设备身份（buvid3/buvid4 经这个节点向 B站要，UA 各不相同，cookie 会话各自一份）。
# 所有节点共用一个 buvid 时，B站把几十个出口 IP 当成同一台设备在狂搜，很快全部返回空包。
# 按节点名存在 proxy/identities.json（重启、订阅刷新后同名节点沿用；直连也有自己的一份）。
IDENT_PATH = os.path.join(node_pool.ROOT_DIR, "proxy", "identities.json")
_UAS = [
    "Mozilla/5.0 (Windows NT 10.0; Win64; x64) AppleWebKit/537.36 (KHTML, like Gecko) Chrome/129.0.0.0 Safari/537.36",
    "Mozilla/5.0 (Windows NT 10.0; Win64; x64) AppleWebKit/537.36 (KHTML, like Gecko) Chrome/130.0.0.0 Safari/537.36 Edg/130.0.0.0",
    "Mozilla/5.0 (Macintosh; Intel Mac OS X 10_15_7) AppleWebKit/537.36 (KHTML, like Gecko) Chrome/131.0.0.0 Safari/537.36",
    "Mozilla/5.0 (Macintosh; Intel Mac OS X 10_15_7) AppleWebKit/605.1.15 (KHTML, like Gecko) Version/17.6 Safari/605.1.15",
    "Mozilla/5.0 (Windows NT 10.0; Win64; x64; rv:131.0) Gecko/20100101 Firefox/131.0",
    "Mozilla/5.0 (X11; Linux x86_64) AppleWebKit/537.36 (KHTML, like Gecko) Chrome/128.0.0.0 Safari/537.36",
    "Mozilla/5.0 (Windows NT 10.0; Win64; x64) AppleWebKit/537.36 (KHTML, like Gecko) Chrome/127.0.0.0 Safari/537.36",
    "Mozilla/5.0 (Macintosh; Intel Mac OS X 14_5) AppleWebKit/537.36 (KHTML, like Gecko) Chrome/130.0.0.0 Safari/537.36",
]
current_ident: contextvars.ContextVar[dict | None] = contextvars.ContextVar("current_ident", default=None)
_idents: dict[str, dict] = {}
_idents_mtime: int | None = None
_ident_locks: dict[str, asyncio.Lock] = {}
_ident_write_lock = threading.Lock()
_rotate_retry_at: dict[str, float] = {}   # 定期换身份失败的节点：到这个时间（time.time）再试
_START = time.time()


def _load_idents() -> dict[str, dict]:
    """内存缓存跟着文件走：文件 mtime 变了（手工改、别的进程写）就重新读。"""
    global _idents, _idents_mtime
    try:
        mtime = os.stat(IDENT_PATH).st_mtime_ns
    except OSError:
        mtime = None
    if mtime != _idents_mtime:
        try:
            with open(IDENT_PATH, encoding="utf-8") as f:
                _idents = {k: v for k, v in json.load(f).items() if v.get("buvid3") and v.get("buvid4")}
        except (OSError, ValueError, AttributeError):
            _idents = {}
        _idents_mtime = mtime
    return _idents


def _write_ident(name: str, entry: dict) -> None:
    """只改这一个节点：加锁后先读盘上最新内容再合并，临时文件 + rename 原子替换，权限 600。"""
    global _idents_mtime
    try:
        import fcntl
    except ImportError:
        fcntl = None
    os.makedirs(os.path.dirname(IDENT_PATH), exist_ok=True)
    with _ident_write_lock, open(IDENT_PATH + ".lock", "a") as lk:
        if fcntl is not None:
            fcntl.flock(lk, fcntl.LOCK_EX)   # 跨进程也串行（维护脚本和 fjsys 同时写）
        _load_idents()
        _idents[name] = entry
        tmp = IDENT_PATH + ".tmp"
        old = os.umask(0o077)
        try:
            with open(tmp, "w", encoding="utf-8") as f:
                json.dump(_idents, f, ensure_ascii=False, indent=1)
            try:
                os.chmod(tmp, 0o600)
            except OSError:
                pass
            os.replace(tmp, IDENT_PATH)
        finally:
            os.umask(old)
        _idents_mtime = os.stat(IDENT_PATH).st_mtime_ns


async def _activate(node) -> dict:
    """经这个节点自己的代理向 B站要一对 buvid 并激活（UA 按节点名固定）。要不到抛异常。"""
    from bilibili_api.utils.network import _active_buvid, _get_spi_buvid
    ua = _UAS[sum(node.name.encode()) % len(_UAS)]
    ident = {"name": node.name, "ua": ua}
    t1 = node_pool.current_proxy.set(node.proxy)
    t2 = current_ident.set(ident)
    try:
        spi = await asyncio.wait_for(_get_spi_buvid(), node_pool.REQUEST_TIMEOUT)
        b3, b4 = spi["b_3"], spi["b_4"]
        ident.update(buvid3=b3, buvid4=b4)
        try:
            await asyncio.wait_for(_active_buvid(b3, b4), node_pool.REQUEST_TIMEOUT)
        except Exception as exc:   # noqa: BLE001  激活失败不致命，buvid 照样能用
            print(f"[节点] {node.name} buvid 激活失败：{type(exc).__name__}", flush=True)
    finally:
        current_ident.reset(t2)
        node_pool.current_proxy.reset(t1)
    return {"buvid3": b3, "buvid4": b4, "ua": ua, "created": int(time.time())}


async def node_identity(node) -> dict:
    """这个节点的设备身份；没有就经这个节点向 B站要一个 buvid 并激活，存盘。失败抛异常（算节点故障）。"""
    hit = _load_idents().get(node.name)
    if hit:
        return {**hit, "name": node.name}
    lock = _ident_locks.setdefault(node.name, asyncio.Lock())
    async with lock:
        hit = _load_idents().get(node.name)
        if hit:
            return {**hit, "name": node.name}
        entry = await _activate(node)
        _write_ident(node.name, entry)
        print(f"[节点] {node.name} 新设备身份", flush=True)
        return {**entry, "name": node.name}


# ===== 换身份。在途请求手里拿的是旧身份的副本，照常用完；之后的请求拿新身份。
# 定期：每个节点在 IDENT_MAX_AGE 窗口里有一个固定槽位（按节点名排序，第 i 个在 i/N 处），
#   到期时间 = 创建之后的下一个槽位时刻。所以一起换过的节点下一次也按槽位均匀错开，之后每个节点正好 IDENT_MAX_AGE 换一次。
#   IDENT_CHECK_SEC 每轮最多换一个只是安全上限。没有 created 的旧身份按“启动后 IDENT_STAGGER_SEC 内随机某个时刻到期”处理。
# 空包：这个节点立刻停用（rotating），后台换身份，换好再放回来。
def _ident_due(name: str, entry: dict, names=None) -> float:
    created = entry.get("created")
    if not created:
        import random
        return _START + random.Random(name).uniform(60.0, max(node_pool.IDENT_STAGGER_SEC, 61.0))
    names = sorted(names if names is not None else _load_idents())
    age = node_pool.IDENT_MAX_AGE
    offset = (names.index(name) if name in names else 0) / max(len(names), 1) * age
    k = (created - offset) // age + 1
    return k * age + offset   # created 之后第一个槽位时刻


def _expiry_summary(idents: dict, now: float) -> str:
    dues = sorted(_ident_due(k, v, list(idents)) for k, v in idents.items())
    fmt = lambda t: datetime.datetime.fromtimestamp(t).strftime("%m-%d %H:%M:%S")
    overdue = sum(1 for t in dues if t <= now)
    nxt = [t for t in dues if t > now]
    gap = min((b - a for a, b in zip(nxt, nxt[1:])), default=0.0)
    return (f"{len(idents)} 个身份，每个 {node_pool.IDENT_MAX_AGE / 3600:g} 小时换一次（按槽位错开）；已到期 {overdue} 个；"
            f"接下来：{'、'.join(fmt(t) for t in nxt[:5]) or '-'}；相邻最小间隔 {gap / 60:.0f} 分钟")


async def _swap_identity(node) -> bool:
    lock = _ident_locks.setdefault(node.name, asyncio.Lock())
    async with lock:
        try:
            entry = await _activate(node)
        except Exception as exc:   # noqa: BLE001
            print(f"[身份] {node.name} 换身份失败，沿用旧身份：{type(exc).__name__}", flush=True)
            return False
        _write_ident(node.name, entry)
    return True


async def rotate_once(now: float | None = None) -> str | None:
    """挑一个最该换的节点换身份（只挑没有在途请求、没在换的）。返回换掉的节点名。失败保留旧身份，IDENT_RETRY_SEC 后再试。"""
    now = time.time() if now is None else now
    idents = _load_idents()
    due = []
    for node in node_pool.pool().nodes:
        entry = idents.get(node.name)
        if (not entry or node.offline or node.rotating or node.inflight > 0
                or now < _rotate_retry_at.get(node.name, 0.0)):
            continue
        at = _ident_due(node.name, entry)
        if at <= now:
            due.append((at, node))
    if not due:
        return None
    node = min(due, key=lambda x: x[0])[1]
    if not await _swap_identity(node):
        _rotate_retry_at[node.name] = now + node_pool.IDENT_RETRY_SEC
        return None
    _rotate_retry_at.pop(node.name, None)
    print(f"[身份] {node.name} 已换新身份", flush=True)
    return node.name


_packet_tasks: set = set()


def rotate_after_packet(node) -> None:
    """空包：节点马上停用，后台换身份；换好放回来。换失败也放回来，但按失败冷却。"""
    if node.rotating:
        return
    node.rotating = True
    pool = node_pool.pool()

    async def run() -> None:
        ok = False
        try:
            ok = await _swap_identity(node)
            if ok:
                print(f"[身份] {node.name} 空包，已换新身份", flush=True)
        finally:
            node.rotating = False
            if ok:
                node.fails, node.cool_until = 0, 0.0
            else:
                node.fails += 1
                node.cool_until = time.monotonic() + min(node_pool.COOL_BASE * 2 ** (node.fails - 1), node_pool.COOL_MAX)
            try:
                pool._pump()
            except RuntimeError:
                pass
    task = asyncio.get_running_loop().create_task(run())
    _packet_tasks.add(task)
    task.add_done_callback(_packet_tasks.discard)


async def rotate_loop() -> None:
    print(f"[身份] 定期换身份：{_expiry_summary(_load_idents(), time.time())}（安全上限每 {node_pool.IDENT_CHECK_SEC:g} 秒一个）", flush=True)
    while True:
        await asyncio.sleep(node_pool.IDENT_CHECK_SEC)
        try:
            await rotate_once()
        except Exception as exc:   # noqa: BLE001
            print(f"[身份] 换身份出错：{type(exc).__name__}: {exc}", flush=True)


register_client("aiohttp_routed", RoutedAioHTTPClient)
select_client("aiohttp_routed")
from bilibili_api import search

if TYPE_CHECKING:
    from backend.rank.season import SeasonContext


class RankRun(Protocol):
    season: SeasonContext
    page_count: dict
    page_cache: dict
    inflight: dict
    stats: dict
    packet_open: dict


DOUGA_TID = int(search.VideoZoneTypes.DOUGA.value)   # 动画区（bilibili-api-python 17.4.2）


NODE_TRIES = 3          # 一页最多换几个节点试（412 / 风控空包 / 超时 / 连不上才换）
_probe_started = False


async def _probe(node) -> bool:
    """健康巡检：经这个节点请求一个很轻的 B站接口。"""
    token = node_pool.current_proxy.set(node.proxy)
    try:
        res = await Api(url="https://api.bilibili.com/x/web-interface/zone", method="GET").result
        return isinstance(res, dict)
    finally:
        node_pool.current_proxy.reset(token)


def _local_proxy_refused(exc: BaseException) -> bool:
    """连本机代理端口被拒（mihomo 没起来 / 刚切换）。连上代理后节点自己连不上 B站不算。"""
    seen, cur = set(), exc
    while cur is not None and id(cur) not in seen:
        seen.add(id(cur))
        if isinstance(cur, ConnectionRefusedError):
            return True
        name = type(cur).__name__
        if name == "ClientProxyConnectionError":
            return True
        cur = cur.__cause__ or cur.__context__
    return False


def _ensure_probe() -> None:
    global _probe_started
    if not _probe_started:
        _probe_started = True
        loop = asyncio.get_running_loop()
        loop.create_task(node_pool.pool().probe_loop(_probe))
        loop.create_task(rotate_loop())


def enrich_video(v: dict) -> dict:
    if v.get("_enriched"):
        return v
    raw_tags = [t.strip() for t in str(v.get("tag", "")).split(",") if t.strip()]
    cleaned_tags = [key for tag in raw_tags if (key := match_key(tag))]
    title_key = match_key(clean_html(v.get("title", "")))
    v["parsed_tags"] = raw_tags
    v["parsed_tags_lower"] = cleaned_tags
    v["parsed_tags_set"] = set(cleaned_tags)
    v["title_clean"] = title_key
    v["_enriched"] = True
    return v


FAST_SEARCH_ORDER = search.OrderVideo.CLICK.value
CLICK_ORDER = search.OrderVideo.CLICK.value
DEEP_SEARCH_ORDER = search.OrderVideo.TOTALRANK.value
_packet_subject: contextvars.ContextVar[tuple | None] = contextvars.ContextVar("packet_subject", default=None)
_abort_on_empty: contextvars.ContextVar[bool] = contextvars.ContextVar("abort_on_empty", default=False)


class EmptyPacketAbort(Exception):
    """这一轮遇到空包，不再继续请求。"""


_anime_bounds: contextvars.ContextVar[tuple[int, int] | None] = contextvars.ContextVar(
    "anime_bounds", default=None,
)


PAST_WINDOW_MIN_DAYS = 120   # 往季时间窗最短天数
PAST_WINDOW_MAX_DAYS = 720   # 往季时间窗最长天数；同 IP 没有下一部时就用这个


@functools.lru_cache(maxsize=4096)
def _next_ip_premiere(bgm_id: int) -> tuple[str, str] | None:
    """同 ip_id 里开播比这部晚、有 ip_order 的下一部 (开播日, 名字)；没有返回 None。"""
    from backend.lib import db
    with db.read_only() as conn:
        row = conn.execute("SELECT ip_id, start_date FROM anime WHERE bgm_id=?", (int(bgm_id),)).fetchone()
        if not row or row[0] is None or not row[1]:
            return None
        nxt = conn.execute(
            "SELECT start_date, name_cn FROM anime WHERE ip_id=? AND ip_order IS NOT NULL"
            " AND start_date > ? AND bgm_id <> ? ORDER BY start_date LIMIT 1",
            (row[0], row[1], int(bgm_id))).fetchone()
    return (str(nxt[0])[:10], str(nxt[1])) if nxt else None


def clear_window_cache() -> None:
    _next_ip_premiere.cache_clear()


def past_window_days(start: datetime.date, bgm_id: int | None) -> int:
    """往季窗长：开播 → 同 IP 下一个 ip_order 作品开播的前一天，夹在 [120, 720] 天；没有下一部（或没有 bgm_id）720 天。"""
    nxt = _next_ip_premiere(int(bgm_id)) if bgm_id else None
    if not nxt:
        return PAST_WINDOW_MAX_DAYS
    try:
        days = (datetime.date.fromisoformat(nxt[0]) - start).days
    except ValueError:
        return PAST_WINDOW_MAX_DAYS
    return max(PAST_WINDOW_MIN_DAYS, min(PAST_WINDOW_MAX_DAYS, days))


def anime_search_window(start_date: str, season: "SeasonContext", bgm_id: int | None = None) -> tuple[int, int]:
    """投稿时间窗（上海时间，开播日 0 点起）。没有开播日直接报错。
    往季：开播日起 past_window_days 天（到同 IP 下一部开播前，夹在 120–720 天）；超过今天就截到今天，起点往前推到至少 120 天。
    当季：[开播日, 今天]，不足 CURRENT_WINDOW_MIN_DAYS（30）天（含未开播）就把起点往前推：起点 = min(开播日, 今天−30 天)。"""
    try:
        start = datetime.date.fromisoformat(str(start_date or "")[:10])
    except ValueError:
        raise ValueError(f"没有开播日，算不了热度：{start_date!r}") from None
    begin_dt = timeutil.day_start(start)
    if season.history:
        days = past_window_days(start, bgm_id)
        end_dt = timeutil.day_end(start + datetime.timedelta(days=days - 1))
        now_dt = timeutil.from_ts(season.now)
        if end_dt > now_dt:
            end_dt = now_dt
            floor_dt = timeutil.day_start((now_dt - datetime.timedelta(days=PAST_WINDOW_MIN_DAYS - 1)).date())
            begin_dt = min(begin_dt, floor_dt)
    else:
        end_dt = timeutil.from_ts(season.now)
        floor_dt = end_dt - datetime.timedelta(days=int(config.CURRENT_WINDOW_MIN_DAYS))
        if floor_dt < begin_dt:
            begin_dt = floor_dt
    return int(begin_dt.timestamp()), int(end_dt.timestamp())


def bind_search_window(start_date: str, season: "SeasonContext", bgm_id: int | None = None) -> None:
    """给当前 asyncio 任务绑定这部番的投稿时间窗（contextvar，只作用于这个任务）。角色用所属番的 bgm_id。"""
    _anime_bounds.set(anime_search_window(start_date, season, bgm_id))


def search_pubtime_bounds(season: "SeasonContext | None" = None) -> tuple[int, int]:
    """每部番自己的投稿时间窗。必须先 bind_search_window（或 name_heat 直接设好），没绑就报错。"""
    bounds = _anime_bounds.get()
    if bounds is None:
        raise RuntimeError("搜索没有绑定时间窗")
    return bounds


def resolved_search_order(order: str | None, season: "SeasonContext | None") -> str:
    if order:
        return order
    if season is not None and season.history:
        return FAST_SEARCH_ORDER
    return DEEP_SEARCH_ORDER


def zone_tid() -> int:
    return DOUGA_TID


def search_error_kind(exc: Exception) -> str:
    """B站搜索失败分五类：风控、超时、连不上、csrf、接口拒绝。其余算程序错误。
    csrf（-111 csrf校验失败）是这个节点的设备身份坏了：换节点重试，并丢掉它存的身份下次重新要。"""
    name = type(exc).__name__
    text = f"{name}: {exc}"
    lowered = text.lower()
    status = getattr(exc, "status", None)
    code = getattr(exc, "code", None)
    if status == 412 or code in (-412, 412) or name == "WbiRetryTimesExceedException":
        return "blocked"
    if any(word in text for word in ("412", "-412", "风控", "拦截")):
        return "blocked"
    if any(word in lowered for word in ("timeout", "timed out", "超时")):
        return "timeout"
    if code in (-111, 111) or "-111" in text or "csrf" in lowered:
        return "csrf"
    if status is not None or name == "ResponseCodeException":
        return "api"
    if any(word in lowered for word in (
        "ssl", "certificate", "connect", "connection", "proxy",
        "dns", "gaierror", "unreachable", "refused", "reset",
    )):
        return "offline"
    return "failed"


def _int_or_none(value):
    try:
        return int(value) if value is not None else None
    except (TypeError, ValueError):
        return None


def classify_search_response(res, page: int | None = None) -> str:
    """把 B站 搜索返回细分成几类，便于记录。

    videos      有视频列表
    no_result   numResults 为 0，确认没结果
    past_last   页码超过 numPages，翻过了最后一页（不是风控）
    voucher     data 里带 v_voucher，风控软拦截
    no_list     声称有结果但没视频列表，也没 v_voucher，原因不明
    not_dict    返回不是 dict
    """
    if isinstance(res, list):
        return "videos" if any(isinstance(v, dict) for v in res) else "not_dict"
    if not isinstance(res, dict):
        return "not_dict"
    result = res.get("result")
    if isinstance(result, list) and any(isinstance(v, dict) for v in result):
        return "videos"
    if "v_voucher" in res:
        return "voucher"
    num_results = _int_or_none(res.get("numResults"))
    if num_results == 0:
        return "no_result"
    num_pages = _int_or_none(res.get("numPages"))
    cur_page = page if page is not None else _int_or_none(res.get("page"))
    if num_pages is not None and cur_page is not None and cur_page > num_pages:
        return "past_last"
    return "no_list"


def _search_page_outcome(res, page: int | None = None) -> tuple[list[dict], str]:
    """区分有视频、确认无结果、空包。

    确认无结果：numResults 为 0，或页码超过 numPages（翻过最后一页），且没有 v_voucher。
    空包：data 里带 v_voucher，或声明有结果却没有视频列表。
    """
    kind = classify_search_response(res, page)
    if kind == "videos":
        source = res if isinstance(res, list) else res.get("result")
        return [v for v in source if isinstance(v, dict)], "videos"
    if kind in ("no_result", "past_last"):
        return [], "empty"
    return [], "packet"


class SearchPage:
    """一页搜索结果。kind 为 videos、empty、packet。空包和确认没视频不是同一种。"""

    def __init__(self, videos: list[dict], kind: str):
        self.videos = videos
        self.kind = kind


def is_empty_packet(kind: str) -> bool:
    return kind == "packet"


def is_real_empty(kind: str) -> bool:
    """确认没有视频。空包不在这里。"""
    return kind == "empty"


async def bili_search_api(params: dict):
    """真正请求 B站搜索接口，返回 data。带上当前节点的 buvid（没有节点身份时用库里的全局 buvid）。"""
    api = search.API["search"]["web_search_by_type"]
    ident = current_ident.get()
    cred = Credential(buvid3=ident["buvid3"], buvid4=ident["buvid4"]) if ident else None
    return await Api(**api, wbi=True, credential=cred).update_params(**params).result


class BiliBiliFetcher:
    """一轮排行（或一次单番热度查询的私有 RankRun）一个。"""

    def __init__(self, run: "RankRun", concurrency_limit: int = SEARCH_CONCURRENCY):
        nodes = len(node_pool.pool().nodes)
        self.sem = asyncio.Semaphore(max(concurrency_limit, min(nodes * node_pool.NODE_MAX_INFLIGHT, config.SEARCH_CONCURRENCY_MAX)))
        self.run = run
        self.season = run.season

    async def _load_search_page(self, keyword: str, page: int, order: str) -> tuple[list[dict], str]:
        begin_s, end_s = search_pubtime_bounds(self.season)
        params = {
            "keyword": keyword,
            "search_type": search.SearchObjectType.VIDEO.value,
            "order": order,
            "page": page,
            "page_size": 42,
            "duration": 0,
            "tids": zone_tid(),
            "pubtime_begin_s": begin_s,
            "pubtime_end_s": end_s,
        }
        res = await bili_search_api(params)
        return self._handle_response(res, keyword, page, order, begin_s, end_s)

    def _handle_response(self, res, keyword, page, order, begin_s, end_s) -> tuple[list[dict], str]:
        run = self.run
        num_pages = _int_or_none(res.get("numPages")) if isinstance(res, dict) else None
        if num_pages is not None and num_pages > 0:
            run.page_count[(keyword, order, begin_s, end_s)] = num_pages
        return _search_page_outcome(res, page)

    async def _request_page(self, keyword: str, page: int, order: str) -> tuple[list[dict], str]:
        """从节点池按优先级分节点请求；节点出问题（412、风控空包、超时、连不上）就冷却它、换下一个节点再试。"""
        _ensure_probe()
        pool = node_pool.pool()
        async with self.sem:
            packets = 0
            for attempt in range(1, NODE_TRIES + 2):
                node = await pool.acquire()
                token = node_pool.current_proxy.set(node.proxy)
                id_token = None
                try:
                    id_token = current_ident.set(await node_identity(node))
                    videos, kind = await asyncio.wait_for(self._load_search_page(keyword, page, order),
                                                          node_pool.REQUEST_TIMEOUT)
                except Exception as exc:
                    kind_err = search_error_kind(exc)
                    if node.proxy and _local_proxy_refused(exc):   # 连不上本机 mihomo：本机故障，不怪节点
                        pool.release(node, False, count=False)
                        pool.local_outage()
                        if attempt < NODE_TRIES:
                            continue
                        raise RuntimeError(f"BILI_API_OFFLINE {keyword} 第{page}页｜本机代理连不上") from exc
                    if kind_err == "csrf":   # -111：搜索词屏蔽。不怪节点、不换节点重试，这个词按 0 条视频算
                        pool.release(node, True, count=False)
                        raise RuntimeError(f"BILI_API_BANNED {keyword} 第{page}页｜-111")
                    node_fault = kind_err in ("blocked", "timeout", "offline")
                    pool.release(node, False, f"{kind_err} {type(exc).__name__}: {exc}", count=node_fault)
                    if node_fault and attempt < NODE_TRIES:
                        continue
                    detail = f"{keyword} 第{page}页｜{type(exc).__name__}: {exc}"
                    prefix = {
                        "blocked": "BILI_API_BLOCKED",
                        "timeout": "BILI_API_TIMEOUT",
                        "offline": "BILI_API_OFFLINE",
                        "api": "BILI_API_REJECTED",
                    }.get(kind_err, "BILI_API_FAILED")
                    raise RuntimeError(f"{prefix} {detail}") from exc
                except BaseException:
                    pool.release(node, True, count=False)
                    raise
                finally:
                    if id_token is not None:
                        current_ident.reset(id_token)
                    node_pool.current_proxy.reset(token)
                if kind == "packet":   # 风控空包：这个节点立刻换身份（换好前不用），这一页改派给别的节点一次
                    packets += 1
                    rotate_after_packet(node)
                    pool.release(node, True, count=False)
                    if packets < 2 and pool.any_usable():
                        continue
                    return videos, kind   # 改派的也空包 / 没有可用节点：交给原来的空包处理（中止）
                pool.release(node, True)
                return videos, kind
            raise RuntimeError(f"BILI_API_FAILED {keyword} 第{page}页｜节点都试过了")

    def _remember_page(self, key: tuple, videos: list[dict]) -> list[dict]:
        for video in videos:
            enrich_video(video)
        self.run.page_cache[key] = videos
        return videos

    async def fetch_page(self, keyword: str, page: int = 1, *, order: str | None = None) -> SearchPage:
        """空包不是没视频。这里只请求一次，空包由调用方标记，留给排行榜上重跑。"""
        keyword = common.strip_search_marks(keyword)
        if not keyword:
            return SearchPage([], "empty")
        order_value = resolved_search_order(order, self.season)
        bounds = search_pubtime_bounds(self.season)
        return await self._fetch_page_order(keyword, page, order_value, bounds)

    async def _fetch_page_order(self, keyword: str, page: int, order_value: str, bounds: tuple) -> SearchPage:
        run = self.run
        cache_key = (keyword, page, order_value, *bounds)
        cached = run.page_cache.get(cache_key)
        if cached is not None:
            return SearchPage(cached, "videos")
        known_pages = run.page_count.get((keyword, order_value, *bounds))
        if known_pages is not None and page > known_pages:
            # 已知总页数，翻过最后一页不再请求
            return SearchPage([], "empty")
        pending = run.inflight.get(cache_key)
        if pending is not None:
            # 同一页已经在请求，等它的结果，不重复发请求
            results, kind = await asyncio.shield(pending)
        else:
            fut = asyncio.get_running_loop().create_future()
            run.inflight[cache_key] = fut
            try:
                results, kind = await self._request_page(keyword, page, order_value)
            except RuntimeError as exc:
                if not str(exc).startswith("BILI_API_BANNED"):
                    if not fut.done():
                        fut.set_exception(exc)
                        fut.exception()
                    raise
                print(f"[搜索词屏蔽] {keyword} 第{page}页 -111，按 0 条视频算", flush=True)
                results, kind = [], "banned"
                run.page_count[(keyword, order_value, *bounds)] = 0   # 这个词后面的页不再请求
                if not fut.done():
                    fut.set_result((results, kind))
            except BaseException as exc:
                if not fut.done():
                    fut.set_exception(exc)
                    fut.exception()  # 没人等时不报未取回的异常
                raise
            else:
                fut.set_result((results, kind))
            finally:
                run.inflight.pop(cache_key, None)
        if results:
            return SearchPage(self._remember_page(cache_key, results), "videos")
        if kind == "banned" or is_real_empty(kind):
            return SearchPage([], "empty")
        return SearchPage([], "packet")


async def load_page_or_park(fetcher, keyword: str, page: int, accept, *, order: str | None = None) -> str:
    """请求一页。有视频就交给 accept(SearchPage)。空包只标记，返回 packet。确认没视频返回 empty。"""
    fetched = await fetcher.fetch_page(keyword, page, order=order)
    run = fetcher.run
    run.stats["requests"] = run.stats.get("requests", 0) + 1
    if is_real_empty(fetched.kind):
        return "empty"
    if is_empty_packet(fetched.kind):
        park_search_page(run, f"{keyword} 第{page}页")
        return "packet"
    accept(fetched)
    return "videos"


def park_search_page(run: "RankRun", label: str) -> None:
    """记下空包。整轮计算里遇到空包就结束，不再继续请求。"""
    subject = _packet_subject.get()
    if subject is not None:
        run.packet_open[subject] = run.packet_open.get(subject, 0) + 1
    print(f"[搜索] {label} 空包", flush=True)
    if _abort_on_empty.get():
        raise EmptyPacketAbort("B站故意返回空包，请过几分钟再试")


async def paginate_keyword(fetcher: BiliBiliFetcher, keyword: str, max_pages: int, consume_page, heat_total) -> int:
    """翻页搜索；从第 2 页起，本页新增热度占累计低于 PAGE_HEAT_GAIN_STOP 就停。返回实际翻到的有视频页数。"""
    turned = 0
    for page in range(1, max_pages + 1):
        h_before = heat_total()
        kind = await load_page_or_park(fetcher, keyword, page, lambda fetched: consume_page(fetched.videos))
        if kind == "empty":
            break
        if kind == "packet":
            continue
        turned += 1
        h_after = heat_total()
        if page > 1 and h_after > 0 and (h_after - h_before) / h_after < PAGE_HEAT_GAIN_STOP:
            break
    return turned
