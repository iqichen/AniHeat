"""数据接口：单番 B站热度（heat）、续作曲线列表/详情（curve）。
"""
from __future__ import annotations


# ===== heat_api：/api/heat：查一部番的 B站热度。排队、1 秒间隔、一天内存缓存都在 name_heat 里；和排行共用 B站限速器。
import datetime

from backend.lib import timeutil

from backend.rank import name_heat
from backend.rank import names_db
from backend.animedb.catalog_sync import ip_heat_target as catalog_ip_target, ip_override, record_ip_heat
from backend.lib import db
from backend.lib.db import ANIME_DB as DB
from backend.server.runtime import loop
from backend.server.response import friendly_error
from backend.server.response import Response, json_response



def _keywords(bgm_id: int, title: str) -> str:
    """热度搜索词：IP 中文名和别名（不含日文名，和热度榜一样）；没有才用番名。"""
    out = names_db.ip_search_names(bgm_id) or [title]
    return " / ".join(dict.fromkeys(n for n in out if n))


HEAT_TTL = datetime.timedelta(hours=24)


def _cached_heat(bgm_id: int) -> dict | None:
    """这部番所属 IP 24 小时内写过的热度直接用。更早的、或还没有的，返回 None，交给现查。"""
    ip = catalog_ip_target(bgm_id)
    if not ip:
        return None
    found = db.query("select bili_heat, heat_updated_at from ip where ip_id=?", (ip["ip_id"],), DB, rows=False)
    if not found or found[0][0] is None:
        return None
    updated = timeutil.parse(found[0][1])
    if updated is None or timeutil.now() - updated >= HEAT_TTL:
        return None
    return {
        "bgm_id": bgm_id, "name": ip["ip_name"], "keyword": _keywords(bgm_id, ip["ip_name"]),
        "start": ip["first_start"], "until": timeutil.iso(updated), "heat": int(found[0][0]), "videos": None,
        "cached": True, "window_end": "", "scope": "ip", "ip_id": ip["ip_id"], "ip_name": ip["ip_name"],
    }


def heat(query: dict) -> Response:
    """/api/heat?bgm_id=&name=番名&start=开播日期。库里的番按所属 IP 算（首播到现在），24 小时内的库存直接返回，过了现查写回 ip 表；库外的番按名字和 start。"""
    bgm_text = query.get("bgm_id", [""])[0].strip()
    name = query.get("name", [""])[0]
    start = query.get("start", [""])[0]
    bgm_id = None
    if bgm_text:
        if not bgm_text.isdigit():
            return json_response(400, {"message": "找不到这部番"})
        bgm_id = int(bgm_text)
        cached = _cached_heat(bgm_id)
        if cached is not None:
            return json_response(200, cached)
        ip = catalog_ip_target(bgm_id)
        fixed = ip_override(ip["ip_id"]) if ip else None
        if fixed is not None:   # 这个 IP 每一季都封禁：不请求，记 0
            record_ip_heat(ip["ip_id"], fixed)
            return json_response(200, {"bgm_id": bgm_id, "name": ip["ip_name"], "keyword": _keywords(bgm_id, ip["ip_name"]),
                                       "start": ip["first_start"], "until": timeutil.iso(), "heat": fixed, "videos": None,
                                       "cached": True, "window_end": "", "scope": "ip", "ip_id": ip["ip_id"],
                                       "ip_name": ip["ip_name"]})
        if not ip and not name.strip():
            return json_response(404, {"message": "热度尚未收录"})

    try:
        result = name_heat.lookup(name, start, loop, bgm_id=bgm_id)
    except name_heat.QueueFull as exc:
        return json_response(429, {"message": str(exc)})
    except TimeoutError as exc:
        return json_response(504, {"message": str(exc) or "计算超时，请稍后再试"})
    except RuntimeError as exc:
        if str(exc).startswith("BILI_API_"):
            print(f"[热度查询] {name} 失败：{exc}", flush=True)
            return json_response(503, {"message": friendly_error(str(exc)).split("\n")[0]})
        raise
    # IP 热度在 name_heat 里算完就写回库了（请求超时也写）
    return json_response(200, result)


# ===== curve_api：/api/curve/list、/api/curve/detail：续作曲线（计算在 curve 包里，这里只是路由）。
from kizashi.inference.service import service as curve_service


def _pending() -> Response | None:
    pending = curve_service.pending()
    if pending is None:
        return None
    return json_response(202 if pending["status"] == "computing" else 503, pending)


def curve_list(query: dict) -> Response:
    """续作曲线全部番。还没算好回 202。"""
    return _pending() or Response(200, curve_service.list_payload())


def curve_detail(query: dict) -> Response:
    """一部番的逐日概率：/api/curve/detail?bgm_id=。"""
    text = query.get("bgm_id", [""])[0].strip()
    if not text.isdigit():
        raise ValueError("找不到这部番")
    pending = _pending()
    if pending is not None:
        return pending
    body = curve_service.detail_body(int(text))
    if body is None:
        return json_response(404, {"message": "没有这部番"})
    return Response(200, body)


def start() -> None:
    curve_service.start()
