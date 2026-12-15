"""读接口：番剧目录（/api/catalog）、已保存的榜单和榜单图（/api/board、/api/poster）。

每次请求自己建 SeasonContext，不看也不改"正在跑的那一轮"，所以排行在跑时这些接口照常可用。
目录只从库读（animedb.catalog_sync.rows_for_season，按 anime.season 分季），不联网、不写缓存。
2016年1月起开放的季度都给勾选列表。
"""
from __future__ import annotations

import datetime
import threading
from contextlib import contextmanager
from io import BytesIO
from weakref import WeakValueDictionary

from backend.lib import timeutil

from backend.lib import common
from backend.lib import config
from backend.rank import heat_cache
from backend.rank import names_db
from backend.rank import poster
from backend.rank.season import SeasonContext


class KeyedLocks:
    def __init__(self):
        self._guard = threading.Lock()
        self._locks = WeakValueDictionary()

    @contextmanager
    def __call__(self, key):
        with self._guard:
            lock = self._locks.get(key)
            if lock is None:
                self._locks[key] = lock = threading.Lock()
        with lock:
            yield


_paint_lock = KeyedLocks()      # 键：季度名。同一季别同时画两张一样的图


# ---------------------------------------------------------------- 目录
def load_rows(season: SeasonContext) -> list[dict]:
    """这一季的目录行，只读库（库里没有这一季就是空）。"""
    from backend.animedb.catalog_sync import rows_for_season
    return rows_for_season(season.key)


def catalog_rows(data: list, *, current: bool = False) -> list[dict]:
    """勾选列表。current 为真是一周新番（当前季），默认勾到 P30；往季 P60，7 分及以上放到 P40。不足 20 部时补到 20 部。"""
    seen: set[str] = set()
    kept: list[dict] = []
    rows: list[dict] = []
    for anime in data:
        title = common.row_title(anime)
        if not title or title in seen:
            continue
        seen.add(title)
        kind = str(anime.get("kind") or "tv")
        if kind not in ("tv", "movie", "ova", "other"):
            kind = "other"
        try:
            rating = int(anime.get("bangumi_rating_total") or 0)
        except (TypeError, ValueError):
            rating = 0
        kept.append(anime)
        bgm = anime.get("bangumi_id")
        try:
            bgm = int(bgm) if bgm is not None and str(bgm).strip() != "" else None
        except (TypeError, ValueError):
            bgm = None
        cn, aliases = names_db.ip_cn_and_aliases(bgm)
        rows.append({
            # 有 Bangumi id 时对外用它。没有的（对不上库的）仍用原名，避免榜上直接消失。
            "id": str(bgm) if bgm else title,
            "bgmId": bgm,
            "title": title,   # 番剧名列：这一季番剧的中文名。搜索仍用 IP 中文名
            "commonName": ", ".join(aliases),   # 常用名列：ip.aliases，网页上可删减；和 IP 中文名一起拿去搜索
            "kind": kind,
            "ratingCount": rating,
            "compute": False,
            "banStatus": str(anime.get("ban_status") or "none"),
            "banLabel": names_db.ban_label(str(anime.get("ban_status") or "")),
        })
    # 没有开播日（库里 start_date 为空）的不默认勾选。搜索词屏蔽的番和普通番用同一条默认勾选。
    # 分位线勾完不足 20 部时，按评分人数从高到低补到 20 部。
    for row, on in zip(rows, common.default_anime_checks(kept, current=current)):
        row["compute"] = on
    # 只在载入时排一次（网页上改勾选不再重排）：勾选的在上，不勾的在下。各组里有角色的在前，再按评分人数从高到低。
    has_cast = {row["id"]: _has_board_cast(row["bgmId"]) for row in rows}
    rows.sort(key=lambda row: (not row["compute"], not has_cast[row["id"]], -row["ratingCount"], row["title"]))
    return rows


def _has_board_cast(bid) -> bool:
    """这部番的勾选列表里有没有角色：有性别的主角或配角。"""
    try:
        bid = int(bid)
    except (TypeError, ValueError):
        return False
    for _cid, _role, rec in names_db.lead_cast(bid):
        if rec.get("gender") in ("男", "女") and _board_name(rec):
            return True
    return False


def _board_name(rec: dict) -> str:
    """网页角色页显示的名字：库里中文名（空则日文名），按分隔符只留前一截。"""
    raw = str(rec.get("name_cn") or "").strip() or str(rec.get("name_jp") or "")
    return common.split_char_family_name(raw)


def cast_payload(bgm_ids: list[int]) -> list[dict]:
    """勾上的番里会上角色榜的人：出场表里有性别的主角和配角（和跑榜角色池同一来源 names_db.lead_cast）。

    番的顺序跟传进来的 id 一样，一部番里按 Bangumi 角色 id 从小到大。
    别名是库里的 character.aliases（不含官名），网页上可改，只对提交的那一轮有效。
    """
    out: list[dict] = []
    for bid in dict.fromkeys(int(b) for b in bgm_ids if b):
        people: list[tuple[int, str, list[str]]] = []
        for cid, _role, rec in names_db.lead_cast(bid):
            if rec.get("gender") not in ("男", "女"):
                continue
            name = _board_name(rec)
            if not name:
                continue
            aliases = [str(a).strip() for a in (rec.get("aliases") or []) if str(a).strip() and str(a).strip() != name]
            people.append((int(cid), name, aliases))
        for cid, name, aliases in sorted(people, key=lambda item: item[0]):
            out.append({"bgmId": bid, "charId": cid, "name": name, "aliases": ", ".join(aliases)})
    return out


def catalog_payload(label: str) -> dict:
    """这一季的勾选列表。"""
    season = SeasonContext.from_label(label)
    return {"season": season.label, "rows": catalog_rows(load_rows(season), current=not season.history)}


def catalog_by_title(rows: list[dict]) -> dict[str, dict]:
    out: dict[str, dict] = {}
    for anime in rows:
        title = common.row_title(anime).strip()
        if title:
            out.setdefault(title, anime)
    return out


def resolve_submitted_title(text: str, rows: dict[str, dict]) -> str:
    """网页提交的目录 id（bgm_id，对不上库的用番名）→ 目录番名。对不上返回空串。"""
    text = text.strip()
    if text in rows:
        return text
    if text.isdigit():
        hits = [title for title, anime in rows.items() if str(anime.get("bangumi_id") or "") == text]
        if len(hits) == 1:
            return hits[0]
    return ""


# ---------------------------------------------------------------- 榜单图
class PosterStore:
    """季度名 -> (榜单时间, PNG)。"""

    def __init__(self) -> None:
        self._mu = threading.Lock()
        self._data: dict[str, tuple[str, bytes]] = {}

    def get(self, label: str) -> tuple[str, bytes] | None:
        with self._mu:
            return self._data.get(label)

    def has(self, label: str) -> bool:
        with self._mu:
            return label in self._data

    def put(self, label: str, stamp: str, png: bytes) -> None:
        with self._mu:
            self._data[label] = (stamp, png)


posters = PosterStore()


def board_time(text: str) -> datetime.datetime:
    try:
        parsed = datetime.datetime.fromisoformat(str(text))
    except ValueError:
        return timeutil.now()
    return timeutil.to_bj(parsed)


def rows_to_board(rows: list, with_anime: bool) -> list:
    built = []
    for row in rows or []:
        if not isinstance(row, list) or len(row) < 2:
            continue
        name = str(row[0])
        info = {"score": int(row[1] or 0)}
        if with_anime:
            name = common.split_char_family_name(name)
            info["anime"] = str(row[2] if len(row) > 2 else "")
        built.append((name, info))
    return built


def badge_rev(record: dict) -> str:
    """海报指纹。改了屏蔽徽章或角色榜要画的名字，榜单时间没变时也重画，海报地址（v=）跟着变。"""
    import hashlib
    from backend.rank import names_db
    rows = (record.get("animes") or [])[:config.DASHBOARD_RANK_COUNT]
    bans = "|".join(names_db.ban_status_by_name(str(r[0])) for r in rows)
    shown = []
    for key in ("males", "females"):
        for row in (record.get(key) or [])[:config.DASHBOARD_RANK_COUNT]:
            if isinstance(row, list) and row:
                shown.append(common.split_char_family_name(str(row[0])))
    text = bans + "#" + "|".join(shown)
    return hashlib.sha1(text.encode()).hexdigest()[:8]


def paint_record(season: SeasonContext, record: dict, key: str = "") -> None:
    """按保存的榜单出图。同一季同一份榜单（时间 + 徽章指纹相同）已经画过就直接用，不再重画。key 给另存的个人结果用（默认季度名）。"""
    key = key or season.label
    stamp = f'{record.get("time") or ""}#{badge_rev(record)}'
    cached = posters.get(key)
    if cached and stamp and cached[0] == stamp:
        return
    rank_n = config.DASHBOARD_RANK_COUNT
    image = poster.draw_dashboard(
        rows_to_board(record.get("animes"), False)[:rank_n],
        rows_to_board(record.get("males"), True)[:rank_n],
        rows_to_board(record.get("females"), True)[:rank_n],
        board_time(str(record.get("time") or "")), season.chart_title,
    )
    buf = BytesIO()
    image.save(buf, format="PNG")
    posters.put(key, stamp, buf.getvalue())


def publish(season: SeasonContext) -> None:
    """一轮算完：按刚保存的这份榜单出图，和之后重新打开时看到的是同一张。"""
    with _paint_lock(season.label):
        record = heat_cache.latest_deep_heat(season)
        if record:
            paint_record(season, record)


def board_payload(label: str, job_id: str = "") -> dict:
    """公共榜单的出图状态。带 jobId 且这一轮榜没满、另存过时，给这一轮自己的结果（partial=True），公共榜单不动。"""
    season = SeasonContext.from_label(label)
    mine = heat_cache.partial_deep_heat(season, job_id) if job_id else None
    if mine:
        key = f"{season.label}#{job_id}"
        with _paint_lock(key):
            paint_record(season, mine, key)
        return {"hasPoster": posters.has(key), "time": mine.get("time") or "", "rev": badge_rev(mine), "partial": True}
    with _paint_lock(season.label):
        record = heat_cache.latest_deep_heat(season)
        if not record:
            return {"hasPoster": False}
        paint_record(season, record)
    return {"hasPoster": posters.has(season.label), "time": record.get("time") or "", "rev": badge_rev(record)}


def poster_png(label: str, job_id: str = "") -> bytes:
    label = label.strip()
    try:
        season = SeasonContext.from_label(label)
        label = season.label
    except ValueError:
        season = None
    if job_id and season is not None:
        mine = heat_cache.partial_deep_heat(season, job_id)
        if mine:
            key = f"{label}#{job_id}"
            with _paint_lock(key):
                paint_record(season, mine, key)
            cached = posters.get(key)
            return cached[1] if cached else b""
    cached = posters.get(label)
    return cached[1] if cached else b""
