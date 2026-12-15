"""监控和统计。只用标准库。

监控：出问题写进 data/web.db 的 event 表，需要的再发提醒（alert.env 里配的 webhook）。
统计：写进 web.db 的 stat 表（不存整段 User-Agent，发帖只记帖子 id）。
按北京时间的日计数在 web.db 的 daily 表：各季生成和下载次数、点开过的续作、当天发帖数（访问 PV、导出数由 visits 写）。
alert.env 放在项目目录，一行一个 KEY=VALUE，里面有密钥，不要打包、不要发给别人。
"""
from __future__ import annotations

import collections
import json
import os
import re
import threading
import time
import traceback
import urllib.request

from backend.lib import config

from backend.lib import db
from backend.lib.db import APP_DIR, LOG_DIR
RUNNING_PATH = os.path.join(LOG_DIR, ".running")     # 进程活着时才有；启动时还在说明上次没正常退出
ALERT_ENV_PATH = os.path.join(APP_DIR, "alert.env")
from backend.lib import timeutil
TRACE_MAX = 2000          # 报错堆栈只留最后这么多字
UA_MAX = 200

_write_mu = threading.Lock()
_alert_mu = threading.Lock()
_alert_last: dict[str, float] = {}       # 提醒种类 -> 上次发出的时间，去重用
_recent: collections.deque = collections.deque(maxlen=20)   # 最近的事件，提醒里带上
_stopped = False


def now_text() -> str:
    return timeutil.iso()


def _extra_json(row: dict, cols: tuple) -> str | None:
    rest = {k: v for k, v in row.items() if k not in cols}
    return json.dumps(rest, ensure_ascii=False, default=str) if rest else None


EVENT_COLS = ("time", "kind", "summary")
STAT_COLS = ("time", "kind", "ip", "country", "device", "os", "vid")  # 前两列进 stat，其余进 visitor


def _insert_event(row: dict) -> None:
    with _write_mu:
        con = db.web()
        try:
            con.execute("INSERT INTO event(time, kind, summary, extra) VALUES (?,?,?,?)",
                        (row["time"], row["kind"], row.get("summary"), _extra_json(row, EVENT_COLS)))
        finally:
            con.close()


def trace_tail(exc: BaseException | None) -> str:
    if exc is None:
        return ""
    text = "".join(traceback.format_exception(type(exc), exc, exc.__traceback__))
    return text[-TRACE_MAX:]


# ---------------------------------------------------------------- 监控

def record_event(kind: str, summary: str, exc: BaseException | None = None, **extra) -> dict:
    """写一条事件，不发提醒。写失败只打印，不影响主流程。"""
    row = {"time": now_text(), "kind": kind, "summary": summary}
    row.update({k: v for k, v in extra.items() if v is not None})
    if exc is not None:
        row["error"] = f"{type(exc).__name__}: {exc}"[:500]
        row["trace"] = trace_tail(exc)
    _recent.append({k: row[k] for k in ("time", "kind", "summary") })
    try:
        _insert_event(row)
    except Exception as err:
        print(f"[监控] 事件没写进去: {err}", flush=True)
    print(f"[监控] {kind} {summary}", flush=True)
    return row


def report(kind: str, summary: str, exc: BaseException | None = None, **extra) -> None:
    """出问题：写事件，再发提醒。"""
    record_event(kind, summary, exc, **extra)
    alert(kind, summary)


def _alert_settings() -> dict[str, str]:
    """每次发提醒时现读 alert.env，加了文件不用重启。环境变量优先。"""
    values: dict[str, str] = {}
    try:
        with open(ALERT_ENV_PATH, encoding="utf-8") as fh:
            for line in fh:
                line = line.strip()
                if not line or line.startswith("#") or "=" not in line:
                    continue
                key, value = line.split("=", 1)
                values[key.strip()] = value.strip().strip('"').strip("'")
    except FileNotFoundError:
        pass
    except Exception as err:
        print(f"[监控] alert.env 读不出来: {err}", flush=True)
    for key in ("FJ_ALERT_URL", "FJ_ALERT_KEY", "FJ_ALERT_HEADER", "FJ_ALERT_HEADER_FORMAT", "FJ_ALERT_HOST"):
        if os.environ.get(key):
            values[key] = os.environ[key]
    return values


def alert(kind: str, summary: str) -> None:
    """发提醒。同一种 ALERT_DEDUPE_SEC 内只发一次；没配地址就只记日志。后台线程发，不卡请求。"""
    settings = _alert_settings()
    url = settings.get("FJ_ALERT_URL", "")
    if not url:
        return
    with _alert_mu:
        now = time.time()
        if now - _alert_last.get(kind, 0.0) < config.ALERT_DEDUPE_SEC:
            return
        _alert_last[kind] = now
    payload = {
        "kind": kind,
        "summary": summary,
        "time": now_text(),
        "host": settings.get("FJ_ALERT_HOST") or "aniheat",
        "recent": list(_recent)[-5:],
    }
    threading.Thread(target=_send_alert, args=(url, settings, payload), name="alert", daemon=True).start()


def _send_alert(url: str, settings: dict[str, str], payload: dict) -> None:
    try:
        headers = {"Content-Type": "application/json; charset=utf-8", "User-Agent": "fjsys-monitor"}
        key = settings.get("FJ_ALERT_KEY", "")
        if key:
            header = settings.get("FJ_ALERT_HEADER") or "Authorization"
            fmt = settings.get("FJ_ALERT_HEADER_FORMAT") or "Bearer {key}"
            headers[header] = fmt.replace("{key}", key)
        body = json.dumps(payload, ensure_ascii=False).encode("utf-8")
        req = urllib.request.Request(url, data=body, headers=headers, method="POST")
        with urllib.request.urlopen(req, timeout=10) as resp:
            resp.read(1024)
    except Exception as err:
        # 只写日志，不再提醒，免得套娃。错误里不带地址和密钥。
        record_event("alert_failed", f"提醒没发出去：{type(err).__name__}: {err}"[:300], target=payload.get("kind"))


def _thread_hook(args) -> None:
    if args.exc_type is SystemExit:
        return
    threading.__excepthook__(args)     # 照常打印到控制台
    name = args.thread.name if args.thread else "?"
    report("thread_crash", f"线程 {name} 出了没接住的错：{args.exc_type.__name__}: {args.exc_value}"[:300],
           args.exc_value, thread=name)


def _loop_hook(loop, context: dict) -> None:
    exc = context.get("exception")
    message = str(context.get("message") or "")
    report("loop_error", f"计算循环报错：{message or exc}"[:300], exc)


def install_hooks(loop) -> None:
    """线程里没接住的错、asyncio 循环里的错都记下来并提醒。"""
    threading.excepthook = _thread_hook
    loop.call_soon_threadsafe(loop.set_exception_handler, _loop_hook)


def _load_recent() -> None:
    """启动时把最后几条事件读回内存，提醒里能带上重启前发生了什么。"""
    try:
        con = db.web()
        try:
            rows = con.execute("SELECT time, kind, summary FROM event ORDER BY id DESC LIMIT ?", (_recent.maxlen,)).fetchall()
        finally:
            con.close()
    except Exception:
        return
    for t, k, sm in reversed(rows):
        _recent.append({"time": t, "kind": k, "summary": sm})


def mark_start(**extra) -> None:
    """启动时调用。上次的 .running 还在，说明上次没走正常退出（kill -9、内存不足、断电），记意外重启。"""
    _load_recent()
    previous = None
    try:
        with open(RUNNING_PATH, encoding="utf-8") as fh:
            previous = json.load(fh)
    except FileNotFoundError:
        pass
    except Exception:
        previous = {}
    if previous is not None:
        report("restart_unexpected",
               f"意外重启：{previous.get('time') or '上次'} 启动的进程（pid {previous.get('pid') or '?'}）没有正常退出",
               last_pid=previous.get("pid"), last_start=previous.get("time"))
    row = record_event("start", "服务启动", pid=os.getpid(), **extra)
    try:
        os.makedirs(LOG_DIR, exist_ok=True)
        with open(RUNNING_PATH, "w", encoding="utf-8") as fh:
            json.dump({"pid": os.getpid(), "time": row["time"]}, fh)
    except Exception as err:
        print(f"[监控] .running 没写进去: {err}", flush=True)


def mark_stop(reason: str, **extra) -> None:
    """正常退出（SIGTERM、Ctrl+C、程序结束）时调用，只记一次。"""
    global _stopped
    if _stopped:
        return
    _stopped = True
    record_event("stop", f"服务停止：{reason}", pid=os.getpid(), **extra)
    try:
        os.remove(RUNNING_PATH)
    except FileNotFoundError:
        pass
    except Exception as err:
        print(f"[监控] .running 没删掉: {err}", flush=True)


# ---------------------------------------------------------------- 统计

_LOCAL_PEERS = ("127.0.0.1", "::1", "::ffff:127.0.0.1")


def client_ip(headers, peer: str) -> str:
    """经过 cloudflared（或开发时的 vite 转发）时 socket 对面是本机，真实 IP 在 CF-Connecting-IP / X-Forwarded-For 里。
    对面不是本机（直接连 8765）时不信这两个头，免得被伪造来绕过防爬虫限速。"""
    if peer not in _LOCAL_PEERS:
        return peer[:64]
    ip = (headers.get("CF-Connecting-IP") or "").strip()
    if not ip:
        ip = (headers.get("X-Forwarded-For") or "").split(",")[0].strip()
    return (ip or peer)[:64]


def device_of(ua: str, touch: bool = False) -> tuple[str, str]:
    """从 User-Agent 粗分设备（mobile / tablet / desktop / bot）和系统。
    touch = 前端 cookie fjt=1（多点触控 + 主指针是手指）：平板桌面模式报成 Linux / Mac 电脑时改记 tablet；
    iPadOS 报成 Mac 的系统记 iOS（和老 iPad UA 一致），Android 桌面模式的系统保留 Linux（UA 里分不出来）。"""
    low = ua.lower()
    if not ua or re.search(r"bot|spider|crawl|curl|wget|python|go-http|headless|okhttp|java/", low):
        device = "bot"
    elif "ipad" in low or "tablet" in low or ("android" in low and "mobile" not in low):
        device = "tablet"
    elif re.search(r"iphone|ipod|android|mobile|windows phone|harmonyos|openharmony", low):
        device = "mobile"
    else:
        device = "desktop"
    if re.search(r"iphone|ipad|ipod", low):
        os_name = "iOS"
    elif "harmonyos" in low or "openharmony" in low:
        os_name = "HarmonyOS"
    elif "android" in low:
        os_name = "Android"
    elif "windows" in low:
        os_name = "Windows"
    elif "macintosh" in low or "mac os x" in low:
        os_name = "macOS"
    elif "cros" in low:
        os_name = "ChromeOS"
    elif "linux" in low:
        os_name = "Linux"
    else:
        os_name = "其他"
    if touch and device == "desktop" and os_name in ("Linux", "macOS"):
        device = "tablet"
        if os_name == "macOS":   # Mac 没有触屏，这就是 iPad
            os_name = "iOS"
    return device, os_name


def _cookie_touch(headers) -> bool:
    return bool(re.search(r"(?:^|;\s*)fjt=1(?:;|$)", headers.get("Cookie") or ""))


def note_day(con, row: dict) -> None:
    """把一条统计累进当天的日计数（daily 表）。"""
    kind = row.get("kind")
    day = str(row.get("time") or "")[:10]
    if kind not in ("generate", "save", "curve_open", "talk_post", "talk_roll", "talk_reroll", "talk_delete", "music_play") or len(day) != 10:
        return
    if kind in ("generate", "save"):
        if row.get("season"):
            db.bump_daily(con, day, kind, str(row["season"]))
    elif kind == "curve_open":
        if row.get("bgm_id"):
            db.bump_daily(con, day, kind, str(row["bgm_id"]), row.get("name") or None)
    else:
        db.bump_daily(con, day, kind)


def record_song(title: str, progress: float, skipped: bool) -> None:
    """听完（或切走、关页面）一首歌记一次：song 表只存累计数，不留每次的明细；daily 记当天每首播放数。"""
    try:
        now = now_text()
        with _write_mu:
            con = db.web()
            try:
                con.execute("BEGIN")
                con.execute("INSERT INTO song(title, plays, skips, progress_sum, last_time) VALUES (?,1,?,?,?) "
                            "ON CONFLICT(title) DO UPDATE SET plays = plays + 1, skips = skips + excluded.skips, "
                            "progress_sum = progress_sum + excluded.progress_sum, last_time = excluded.last_time",
                            (title, int(skipped), progress, now))
                db.bump_daily(con, now[:10], "song_play", title)
                if skipped:
                    db.bump_daily(con, now[:10], "song_skip", title)
                con.execute("COMMIT")
            finally:
                con.close()
    except Exception as err:
        print(f"[统计] 听歌没写进去: {err}", flush=True)


def _cookie_vid(headers) -> str:
    """直接打开网页的那次请求带不了 X-Visitor，前端会把访客号另存一份在 cookie fjv 里。"""
    m = re.search(r"(?:^|;\s*)fjv=([A-Za-z0-9_-]{16,64})(?:;|$)", headers.get("Cookie") or "")
    return m.group(1) if m else ""


def record_stat(kind: str, headers, peer: str, **extra) -> None:
    """一条统计。访客号 vid 用来把同一次浏览器里的操作串起来；IP、设备和系统只是附注。

    page_view 打开网页，generate 开始生成某季热度榜，save 下载某季热度图，
    curve_open 点开某部续作详情，curve_export 导出续作图，talk_post 发了一帖（只记帖子 id，正文在 talk.db）。
    """
    try:
        ua = (headers.get("User-Agent") or "")[:UA_MAX]
        device, os_name = device_of(ua, _cookie_touch(headers))
        vid = (headers.get("X-Visitor") or "").strip() or _cookie_vid(headers)
        row = {
            "time": now_text(),
            "kind": kind,
            "ip": client_ip(headers, peer),
            "country": (headers.get("CF-IPCountry") or "").strip()[:8],
            "device": device,
            "os": os_name,
        }
        if re.fullmatch(r"[A-Za-z0-9_-]{16,64}", vid):
            row["vid"] = vid
        row.update({k: v for k, v in extra.items() if v is not None})
        with _write_mu:
            con = db.web()
            try:
                con.execute("BEGIN")
                visitor_id = db.visitor_id(con, row.get("vid"), row.get("ip"), row.get("country"),
                                           row.get("device"), row.get("os"), row["time"])
                con.execute("INSERT INTO stat(time, kind, visitor_id, extra) VALUES (?,?,?,?)",
                            (row["time"], row["kind"], visitor_id, _extra_json(row, STAT_COLS)))
                note_day(con, row)
                con.execute("COMMIT")
            finally:
                con.close()
    except Exception as err:
        print(f"[统计] 没写进去: {err}", flush=True)
