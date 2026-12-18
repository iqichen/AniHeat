"""B站请求的出口节点池 + 单一优先级队列。

- 节点：proxy/nodes.json 里的每个 mihomo 节点（本机一个端口一个节点）再加本机直连。没有节点表（本地开发）就只有直连。
- 优先级：1 = 详情页 /api/heat，2 = 当前季度热度榜，3 = 其余（往季榜、全库热度）。
  所有请求进同一个队列，按（优先级，先来后到）排；哪个节点有空（令牌够、没在冷却、并发没满）就接队头那个。
  高优先级一进来就排到所有低优先级前面，下一个空出来的节点先给它。
- 每个节点自己限速（令牌桶）。412 / 风控空包 / 超时 / 连不上 → 这个节点冷却，连续失败冷却翻倍（30 秒起，最长 10 分钟）。
- 健康检查：冷却到期后节点先“半开”，只放一个请求试；成功恢复，失败继续加倍冷却。另有后台巡检，定时对冷却中的节点发一个很轻的请求。
"""
from __future__ import annotations

import asyncio
import contextvars
import heapq
import itertools
import json
import os
import random
import time

PRIO_DETAIL, PRIO_CURRENT, PRIO_OTHER = 1, 2, 3
bili_priority: contextvars.ContextVar[int] = contextvars.ContextVar("bili_priority", default=PRIO_OTHER)
current_proxy: contextvars.ContextVar[str] = contextvars.ContextVar("current_proxy", default="")

ROOT_DIR = os.path.dirname(os.path.dirname(os.path.dirname(os.path.abspath(__file__))))
NODES_PATH = os.environ.get("ANIHEAT_BILI_NODES") or os.path.join(ROOT_DIR, "proxy", "nodes.json")

NODE_CAPACITY = 3          # 每个节点令牌桶容量
NODE_FILL_SEC = 0.65       # 每个节点每 0.65 秒补一个令牌（和原来全局限速一样，现在是每个节点各自一份）
NODE_MAX_INFLIGHT = 2      # 每个节点同时最多几个请求
COOL_BASE = 30.0
COOL_MAX = 600.0
PROBE_INTERVAL = 120.0     # 后台巡检间隔
REQUEST_TIMEOUT = 15.0     # 单个请求最长等多久（超时算节点故障：冷却、换节点）
DOWN_ALERT_GAP = 1800.0    # “代理节点全挂”提醒最短间隔
OUTAGE_PAUSE = 10.0        # 本机代理连不上（mihomo 挂了）时代理节点暂停几秒，失败不记到节点头上
RELOAD_CHECK_SEC = 30.0    # 多久看一次 nodes.json 有没有更新（订阅定时刷新后热加载，不用重启 AniHeat）
DIRECT = "直连"
EXIT_REFRESH_SEC = 600.0   # 多久重新查一次各节点的真实出口 IP（快速 F 系列出口会轮换）
EXIT_ECHO_URL = "https://api.ipify.org"
EXIT_TIMEOUT = 8.0
RAMP_GAP_START = 0.5       # 开局两次派发之间的间隔（秒），之后每派发一次乘 RAMP_DECAY，降到 RAMP_GAP_MIN 为止
RAMP_GAP_MIN = 0.12
RAMP_DECAY = 0.85
RAMP_IDLE_RESET = 20.0     # 空闲这么久后下一轮重新从慢速起步
JITTER = 0.5               # 每次间隔再乘 1±JITTER 的随机数
IDENT_MAX_AGE = 86400.0    # 每个节点的 B站 设备身份（buvid）用多久换一次（秒，默认 24 小时）
IDENT_CHECK_SEC = 5.0      # 多久看一次有没有到期的身份；每次最多换一个节点（约 5 秒一个）
IDENT_RETRY_SEC = 1800.0   # 定期换身份失败后多久再试（期间沿用旧身份）
IDENT_STAGGER_SEC = 3600.0 # 没有创建时间的旧身份：启动后这段时间内随机错开换掉


def _apply_config() -> None:
    """proxy/scheduler.json 覆盖上面的默认参数（只认已有的名字和数值）。"""
    path = os.environ.get("ANIHEAT_BILI_SCHED") or os.path.join(ROOT_DIR, "proxy", "scheduler.json")
    try:
        with open(path, encoding="utf-8") as f:
            conf = json.load(f)
    except (OSError, ValueError):
        return
    for key, value in conf.items():
        if key in _TUNABLE and isinstance(value, (int, float)) and not isinstance(value, bool):
            globals()[key] = type(globals()[key])(value)


_TUNABLE = ("NODE_CAPACITY", "NODE_FILL_SEC", "NODE_MAX_INFLIGHT", "COOL_BASE", "COOL_MAX",
            "PROBE_INTERVAL", "REQUEST_TIMEOUT", "DOWN_ALERT_GAP", "RELOAD_CHECK_SEC", "EXIT_REFRESH_SEC",
            "RAMP_GAP_START", "RAMP_GAP_MIN", "RAMP_DECAY", "RAMP_IDLE_RESET", "JITTER",
            "IDENT_MAX_AGE", "IDENT_CHECK_SEC", "IDENT_RETRY_SEC", "IDENT_STAGGER_SEC")


_apply_config()


class Bucket:
    """令牌桶 + 在途数。按真实出口 IP 一个（B站按 IP 限流），出口相同的节点共用，等于去重。"""

    def __init__(self) -> None:
        self.tokens = float(NODE_CAPACITY)
        self.last_fill = time.monotonic()
        self.inflight = 0


class Node:
    def __init__(self, name: str, proxy: str, region: str = "", bucket: Bucket | None = None, exit_ip: str = "") -> None:
        self.name, self.proxy, self.region = name, proxy, region
        self.bucket = bucket or Bucket()
        self.exit = exit_ip or ("本机" if not proxy else "")   # 真实出口 IP；查过但查不到时为 None（停用）
        self.cool_until = 0.0
        self.fails = 0            # 连续失败次数
        self.ok = 0
        self.err = 0
        self.last_error = ""
        self.rotating = False     # 空包后正在换身份：换好之前不分请求

    @property
    def inflight(self) -> int:
        return self.bucket.inflight

    @inflight.setter
    def inflight(self, value: int) -> None:
        self.bucket.inflight = value

    @property
    def offline(self) -> bool:
        return self.exit is None

    @property
    def tokens(self) -> float:
        return self.bucket.tokens

    @tokens.setter
    def tokens(self, value: float) -> None:
        self.bucket.tokens = value

    def refill(self, now: float) -> None:
        b = self.bucket
        n = int((now - b.last_fill) / NODE_FILL_SEC)
        if n > 0:
            b.tokens = min(float(NODE_CAPACITY), b.tokens + n)
            b.last_fill += n * NODE_FILL_SEC
        if b.tokens >= NODE_CAPACITY:
            b.last_fill = now

    def half_open(self, now: float) -> bool:
        return self.fails > 0 and now >= self.cool_until

    def free(self, now: float) -> bool:
        if self.offline or self.rotating or now < self.cool_until:
            return False
        limit = 1 if self.half_open(now) else NODE_MAX_INFLIGHT   # 冷却刚结束：只放一个试探
        self.refill(now)
        return self.inflight < limit and self.tokens >= 1

    def next_ready(self, now: float) -> float:
        if now < self.cool_until:
            return self.cool_until - now
        return max(NODE_FILL_SEC - (now - self.bucket.last_fill), 0.01)

    def snapshot(self, now: float) -> dict:
        return {"name": self.name, "region": self.region, "exit": self.exit or "", "offline": self.offline, "cooling": max(0, int(self.cool_until - now)),
                "fails": self.fails, "ok": self.ok, "err": self.err, "inflight": self.inflight}


def load_nodes(path: str = NODES_PATH) -> list[Node]:
    """proxy/nodes.json：{color, nodes: [{name, region, port, exit, enabled}]}（不含任何密码）。再加一个直连。
    enabled=false（gen.py --probe 时连不上 B站的）不用；exit 只是初值，运行中由 NodePool.refresh_exits 实测覆盖。"""
    nodes: list[Node] = []
    buckets: dict[str, Bucket] = {}
    try:
        with open(path, encoding="utf-8") as f:
            data = json.load(f)
        for row in data["nodes"]:   # {"color": 蓝/绿, "nodes": [...]}
            if row.get("enabled", True):
                exit_ip = str(row.get("exit") or "")
                bucket = buckets.setdefault(exit_ip, Bucket()) if exit_ip else None
                nodes.append(Node(str(row["name"]), f"http://127.0.0.1:{int(row['port'])}",
                                  str(row.get("region", "")), bucket, exit_ip))
    except (OSError, ValueError, KeyError, TypeError):
        nodes = []
    if os.environ.get("ANIHEAT_BILI_DIRECT", "1") != "0":
        nodes.append(Node("直连", "", "本机"))
    return nodes




def _mtime(path: str) -> float:
    try:
        return os.stat(path).st_mtime
    except OSError:
        return 0.0


class NodePool:
    def __init__(self, nodes: list[Node] | None = None, path: str | None = None) -> None:
        self.path = path if path is not None else (None if nodes is not None else NODES_PATH)
        self.nodes = nodes if nodes is not None else load_nodes(self.path)
        self._mtime = _mtime(self.path) if self.path else 0.0
        self._checked = time.monotonic()
        self._heap: list[tuple[int, int, asyncio.Future]] = []
        self._seq = itertools.count()
        self._timer: asyncio.TimerHandle | None = None
        self._rr = 0
        self._buckets: dict[str, Bucket] = {}
        self._next_dispatch = 0.0
        self._last_dispatch = -1e9
        self._gap = RAMP_GAP_START
        self._exits_stale = True
        self.regroup()

    # ---- 热加载
    def maybe_reload(self, force: bool = False) -> bool:
        """nodes.json 变了就换节点表：同名同端口的节点保留原对象（限速、冷却、计数都接着用）；
        删掉的节点直接移出（在途请求照常 release，不影响）；新节点加入。返回是否换了。"""
        now = time.monotonic()
        if not self.path or (not force and now - self._checked < RELOAD_CHECK_SEC):
            return False
        self._checked = now
        mtime = _mtime(self.path)
        if mtime == self._mtime:
            return False
        fresh = load_nodes(self.path)
        if len(fresh) <= 1 and len(self.nodes) > 1:   # 新表读不出节点（写坏了）：保留旧的
            return False
        self._mtime = mtime
        # 同名节点保留原对象（冷却、计数接着用），端口换成新的一套（蓝绿切换）；在途请求已经拿着旧端口，照常走完
        old = {n.name: n for n in self.nodes}
        merged = []
        for n in fresh:
            keep = old.get(n.name)
            if keep is not None:
                keep.proxy, keep.region = n.proxy, n.region   # 限速桶、出口沿用旧的，下一次实测再更新
                merged.append(keep)
            else:
                merged.append(n)
        self.nodes = merged
        self._exits_stale = True
        self.regroup()
        print(f"[节点] 节点表已更新：{len(self.nodes)} 个（含直连）", flush=True)
        return True

    # ---- 排队 / 分配
    async def acquire(self, priority: int | None = None) -> Node:
        self.maybe_reload()
        prio = bili_priority.get() if priority is None else priority
        fut = asyncio.get_running_loop().create_future()
        heapq.heappush(self._heap, (prio, next(self._seq), fut))
        self._pump()
        try:
            return await fut
        except asyncio.CancelledError:
            if fut.done() and not fut.cancelled():   # 已分到节点又被取消：还回去
                self.release(fut.result(), True, count=False)
            raise

    _outage_until = 0.0

    def proxy_paused(self, now: float) -> bool:
        return now < self._outage_until

    def local_outage(self) -> None:
        """连不上本机代理端口（connection refused）：是 mihomo 的问题，不是节点的问题。代理节点暂停一会儿，只走直连。"""
        now = time.monotonic()
        if now >= self._outage_until:
            print(f"[节点] 本机代理连不上，代理节点暂停 {int(OUTAGE_PAUSE)} 秒（不记节点失败）", flush=True)
        self._outage_until = now + OUTAGE_PAUSE
        self.maybe_reload(force=True)   # 多半是刚蓝绿切换：立刻读新节点表

    def any_usable(self, exclude=()) -> bool:
        """还有没被停用、没在换身份的节点（冷却中的也算，等一会儿就能用）。"""
        return any(not n.offline and not n.rotating and n not in exclude for n in self.nodes)

    def all_down(self, now: float) -> bool:
        proxied = [n for n in self.nodes if n.name != DIRECT and not n.offline]
        return bool(proxied) and all(now < n.cool_until for n in proxied)

    def _pick(self, now: float) -> Node | None:
        if self.proxy_paused(now):
            free = [n for n in self.nodes if n.name == DIRECT and n.free(now)]
            return free[0] if free else None
        free = [n for n in self.nodes if n.free(now)]
        if not free and self.all_down(now):
            # 代理节点全在冷却：直连即使也在冷却也放行（只限速），不让请求干等；并提醒一次
            direct = next((n for n in self.nodes if n.name == DIRECT), None)
            if direct is not None:
                direct.refill(now)
                if direct.inflight < NODE_MAX_INFLIGHT and direct.tokens >= 1:
                    free = [direct]
            self._alert_down(now)
        if not free:
            return None
        # 健康的优先（没有连续失败），再看令牌多、在途少；同分轮流
        best = min(free, key=lambda n: (n.fails > 0, n.inflight, -n.tokens))
        same = [n for n in free if (n.fails > 0, n.inflight, -n.tokens) == (best.fails > 0, best.inflight, -best.tokens)]
        self._rr += 1
        return same[self._rr % len(same)]

    def _pump(self) -> None:
        if self._timer is not None:
            self._timer.cancel()
            self._timer = None
        now = time.monotonic()
        wait = 0.0
        while self._heap:
            prio, seq, fut = self._heap[0]
            if fut.done():          # 等的人已经走了
                heapq.heappop(self._heap)
                continue
            if now < self._next_dispatch:   # 爬坡 + 抖动：不在同一瞬间把请求全发出去
                wait = self._next_dispatch - now
                break
            node = self._pick(now)
            if node is None:
                break
            heapq.heappop(self._heap)
            node.tokens -= 1
            node.inflight += 1
            self._schedule_next(now)
            fut.set_result(node)
        if self._heap and self.nodes:
            delay = wait or min(n.next_ready(now) for n in self.nodes)
            if self.proxy_paused(now):
                delay = min(delay, self._outage_until - now + 0.01)
            self._timer = asyncio.get_running_loop().call_later(max(delay, 0.02), self._pump)

    def _schedule_next(self, now: float) -> None:
        if now - self._last_dispatch > RAMP_IDLE_RESET:
            self._gap = RAMP_GAP_START
        else:
            self._gap = max(RAMP_GAP_MIN, self._gap * RAMP_DECAY)
        self._last_dispatch = now
        self._next_dispatch = now + self._gap * random.uniform(1 - JITTER, 1 + JITTER)

    # ---- 真实出口 IP：出口相同的节点共用一个桶；查不到出口的节点停用，下次实测恢复
    def regroup(self) -> None:
        live: dict[str, Bucket] = {}
        for n in self.nodes:
            if n.offline:
                continue
            key = n.exit or f"?{n.name}"
            b = live.get(key) or self._buckets.get(key)
            if b is None:
                b = n.bucket if n.bucket not in live.values() else Bucket()
            if n.bucket is not b:
                b.inflight += n.bucket.inflight   # 在途请求跟着搬过去，release 时扣对地方
                n.bucket.inflight = 0
                n.bucket = b
            live[key] = b
        self._buckets = live

    def exit_summary(self) -> str:
        on = [n for n in self.nodes if not n.offline]
        off = [n.name for n in self.nodes if n.offline]
        groups: dict[str, list[str]] = {}
        for n in on:
            groups.setdefault(n.exit or "?", []).append(n.name)
        shared = "；".join(f"{ip}: {'/'.join(ns)}" for ip, ns in groups.items() if len(ns) > 1)
        text = f"{len(on)} 个节点 → {len(groups)} 个出口 IP，停用 {len(off)} 个（查不到出口）"
        if shared:
            text += f"｜共用出口 {shared}"
        if off:
            text += f"｜停用 {'/'.join(off)}"
        return text

    async def refresh_exits(self, echo=None) -> None:
        """经每个代理节点请求一次 IP 回显服务，记下真实出口。echo(node) -> str|None 可替换（测试）。"""
        echo = echo or _echo_exit
        self._exits_stale = False
        nodes = [n for n in self.nodes if n.proxy]
        sem = asyncio.Semaphore(8)

        async def one(n: Node) -> None:
            async with sem:
                try:
                    ip = await echo(n)
                except Exception:   # noqa: BLE001
                    ip = None
            n.exit = ip or None
        await asyncio.gather(*(one(n) for n in nodes))
        self.regroup()
        print(f"[节点] 出口实测：{self.exit_summary()}", flush=True)
        try:
            self._pump()
        except RuntimeError:
            pass

    _last_alert = 0.0

    def _alert_down(self, now: float) -> None:
        if now - self._last_alert < DOWN_ALERT_GAP:
            return
        self._last_alert = now
        text = f"B站代理节点全部不可用（{len(self.nodes) - 1} 个都在冷却），暂时走直连"
        print(f"[节点] {text}", flush=True)
        try:
            from backend.lib import monitor
            monitor.report("bili_nodes_down", text)
        except Exception as exc:   # noqa: BLE001
            print(f"[节点] 提醒失败：{exc}", flush=True)

    def release(self, node: Node, ok: bool, error: str = "", count: bool = True) -> None:
        node.inflight = max(0, node.inflight - 1)
        if count:
            if ok:
                node.ok += 1
                node.fails = 0
                node.cool_until = 0.0
            else:
                node.err += 1
                node.fails += 1
                node.last_error = error[:200]
                node.cool_until = time.monotonic() + min(COOL_BASE * 2 ** (node.fails - 1), COOL_MAX)
                print(f"[节点] {node.name} 冷却 {int(node.cool_until - time.monotonic())} 秒：{node.last_error}", flush=True)
        try:
            self._pump()
        except RuntimeError:   # 没有事件循环（测试里）
            pass

    def status(self) -> list[dict]:
        now = time.monotonic()
        return [n.snapshot(now) for n in self.nodes]

    # ---- 健康巡检：冷却中的节点到期后发一个轻请求试探
    async def probe_loop(self, probe, echo=None) -> None:
        """probe(node) -> bool。只查有连续失败、冷却已到期、没人在用的节点，成功就恢复。
        出口 IP 启动时、节点表更新后、每 EXIT_REFRESH_SEC 重新实测一次。"""
        last_exit = last_probe = -1e9
        while True:
            if self._exits_stale or time.monotonic() - last_exit >= EXIT_REFRESH_SEC:
                await self.refresh_exits(echo)
                last_exit = time.monotonic()
            await asyncio.sleep(min(PROBE_INTERVAL, RELOAD_CHECK_SEC))
            self.maybe_reload()
            now = time.monotonic()
            if now - last_probe < PROBE_INTERVAL:
                continue
            last_probe = now
            for node in [n for n in self.nodes if n.half_open(now) and n.inflight == 0 and not n.offline]:
                node.inflight += 1
                try:
                    good = await probe(node)
                except Exception as exc:   # noqa: BLE001
                    good, err = False, f"{type(exc).__name__}: {exc}"
                else:
                    err = "" if good else "巡检失败"
                self.release(node, good, err)


async def _echo_exit(node: Node) -> str | None:
    import aiohttp
    async with aiohttp.ClientSession(trust_env=False) as sess:
        async with sess.get(EXIT_ECHO_URL, proxy=node.proxy or None,
                            timeout=aiohttp.ClientTimeout(total=EXIT_TIMEOUT)) as resp:
            text = (await resp.text()).strip()
    return text if resp.status == 200 and 6 <= len(text) <= 45 else None


_pool: NodePool | None = None


def pool() -> NodePool:
    global _pool
    if _pool is None:
        _pool = NodePool()
    return _pool
