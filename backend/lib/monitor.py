"""代理池故障写入 web.db，按 alert.env 配置发送去重提醒。"""
from __future__ import annotations

import collections
import json
import os
import threading
import time
import traceback
import urllib.request

from backend.lib import config, db, timeutil

ALERT_ENV_PATH = os.path.join(db.APP_DIR, "alert.env")

TRACE_MAX = 2000          # 报错堆栈只留最后这么多字

_write_mu = threading.Lock()
_alert_mu = threading.Lock()
_alert_last: dict[str, float] = {}       # 提醒种类 -> 上次发出的时间，去重用
_recent: collections.deque = collections.deque(maxlen=20)   # 最近的事件，提醒里带上


def now_text() -> str:
    return timeutil.iso()


def _extra_json(row: dict, cols: tuple) -> str | None:
    rest = {k: v for k, v in row.items() if k not in cols}
    return json.dumps(rest, ensure_ascii=False, default=str) if rest else None


EVENT_COLS = ("time", "kind", "summary")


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
    for key in ("ANIHEAT_ALERT_URL", "ANIHEAT_ALERT_KEY", "ANIHEAT_ALERT_HEADER", "ANIHEAT_ALERT_HEADER_FORMAT", "ANIHEAT_ALERT_HOST"):
        if os.environ.get(key):
            values[key] = os.environ[key]
    return values


def alert(kind: str, summary: str) -> None:
    """发提醒。同一种 ALERT_DEDUPE_SEC 内只发一次；没配地址就只记日志。后台线程发，不卡请求。"""
    settings = _alert_settings()
    url = settings.get("ANIHEAT_ALERT_URL", "")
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
        "host": settings.get("ANIHEAT_ALERT_HOST") or "aniheat",
        "recent": list(_recent)[-5:],
    }
    threading.Thread(target=_send_alert, args=(url, settings, payload), name="alert", daemon=True).start()


def _send_alert(url: str, settings: dict[str, str], payload: dict) -> None:
    try:
        headers = {"Content-Type": "application/json; charset=utf-8", "User-Agent": "aniheat-monitor"}
        key = settings.get("ANIHEAT_ALERT_KEY", "")
        if key:
            header = settings.get("ANIHEAT_ALERT_HEADER") or "Authorization"
            fmt = settings.get("ANIHEAT_ALERT_HEADER_FORMAT") or "Bearer {key}"
            headers[header] = fmt.replace("{key}", key)
        body = json.dumps(payload, ensure_ascii=False).encode("utf-8")
        req = urllib.request.Request(url, data=body, headers=headers, method="POST")
        with urllib.request.urlopen(req, timeout=10) as resp:
            resp.read(1024)
    except Exception as err:
        # 只写日志，不再提醒，免得套娃。错误里不带地址和密钥。
        record_event("alert_failed", f"提醒没发出去：{type(err).__name__}: {err}"[:300], target=payload.get("kind"))
