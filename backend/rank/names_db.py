"""跑榜从 anime.db 读的名字：IP 中文名和别名（ip.name_cn / aliases，日文名不参与搜索；番剧表不存别名，用户定）、角色中文名和别名（character）、出场（appearance，跑榜角色池的唯一来源，见 lead_cast）。

官名拿去搜、写进屏蔽池时按分隔符只留前面一截（common.split_char_family_name）。别名不切。库里的主名可以仍是全名。
共用禁用池同组的各季中文名、IP 中文名和 ip.aliases 也进屏蔽（season_work_names）。只扩屏蔽，搜索名不合并。
挖别名另有两份只挡挖、不影响搜索的名单：名字分段（season_mining_ban_names），
以及片段规则（同ip角色简称）用的整段名字和 IP（season_pool_char_names / char_pool_ips）。

只读，按库文件修改时间缓存。
全程按 bgm_id 取（不按番名对），库不在或读不了时一律返回空。
"""
from __future__ import annotations

import json
import re
import sqlite3
import threading
from pathlib import Path

from backend.lib import config
from backend.lib import manual_lists
from backend.lib import db
from backend.lib.common import _CHAR_NAME_CUTS, _MIDDLE_DOTS, split_char_family_name
from backend.lib.db import ANIME_DB

DB = Path(ANIME_DB)
GENDER = {"female": "女", "male": "男"}

_mu = threading.Lock()
_cache: dict = {"mtime": None}


def _alias_list(raw) -> list:
    """character.aliases / ip.aliases：JSON 数组。有几条库存的是纯文本，照单收成一项，别让整库读失败。"""
    if not raw:
        return []
    try:
        data = json.loads(raw)
    except json.JSONDecodeError:
        text = str(raw).strip()
        return [text] if text else []
    if isinstance(data, list):
        return [str(item).strip() for item in data if str(item).strip()]
    if isinstance(data, str) and data.strip():
        return [data.strip()]
    return []


def _load() -> dict:
    try:
        restricted_ips = manual_lists.settled().restricted_ips
        mtime = (DB.stat().st_mtime, restricted_ips)
    except OSError:
        return {"chars": {}, "apps": {}, "ip_of": {}, "ips": {}, "titles": {}, "restricted_anime": set()}
    with _mu:
        if _cache.get("mtime") == mtime:
            return _cache
        data = {"chars": {}, "apps": {}, "ip_of": {}, "ips": {}, "titles": {}, "restricted_anime": set()}
        try:
            con = sqlite3.connect(f"file:{DB}?mode=ro", uri=True, timeout=10)
            try:
                for bid, ip, order, title in con.execute("select bgm_id, ip_id, ip_order, name_cn from anime where bgm_id is not null"):
                    data["ip_of"][int(bid)] = ip
                    data["titles"][int(bid)] = str(title or "").strip()
                    if order is None or ip in restricted_ips:   # 受限番剧，见 rank/restricted_anime.py
                        data["restricted_anime"].add(int(bid))
                for ip, n, nj, al in con.execute("select ip_id, name_cn, name_jp, aliases from ip"):
                    data["ips"][ip] = {"name_cn": n, "name_jp": nj, "aliases": _alias_list(al)}
                for cid, ip, n, nj, g, al in con.execute(
                        "select bgm_char_id, ip_id, name_cn, name_jp, gender, aliases from character"):
                    data["chars"][int(cid)] = {"ip_id": ip, "name_cn": n, "name_jp": nj, "gender": GENDER.get(g or ""),
                                               "aliases": _alias_list(al)}
                for cid, bid, role in con.execute("select bgm_char_id, bgm_id, role from appearance"):
                    data["apps"].setdefault(int(bid), []).append((int(cid), role))
            finally:
                con.close()
        except sqlite3.Error:
            data = {"chars": {}, "apps": {}, "ip_of": {}, "ips": {}, "titles": {}, "restricted_anime": set()}
        _cache.clear()
        _cache.update(data, mtime=mtime)
        return _cache


def is_restricted_anime(bid) -> bool:
    """受限番剧集合查表；判定口径和规则见 rank/restricted_anime.py（外面一律走 restricted_anime.is_restricted_anime）。"""
    b = _bid(bid)
    return bool(b) and b in _load()["restricted_anime"]


def anime_ip_key(catalog: dict, name: str):
    """番所属 IP（库里 anime.ip_id，按 bgm_id 查）；库里没有就按番名自成一个。同 IP 合并、受限番剧排名都按它。"""
    return ip_of((catalog.get(name) or {}).get("bgm_id")) or ("title", name)


def _bid(bid) -> int | None:
    try:
        return int(bid) if bid else None
    except (TypeError, ValueError):
        return None


def char(cid) -> dict | None:
    try:
        return _load()["chars"].get(int(cid))
    except (TypeError, ValueError):
        return None


def appearances(bid: int | None) -> list[tuple[int, str]]:
    """这部番在库里的出场 [(角色 id, 身份)]，含手动补的。"""
    return list(_load()["apps"].get(int(bid), [])) if bid else []


def lead_cast(bid: int | None) -> list[tuple[int, str, dict]]:
    """跑榜角色池：这部番出场表里的主角/配角 [(角色 id, 身份, 角色行)]，按角色 id 从小到大排（同番角色顺序，和网页角色页一致）。
    角色行不在库、或中文名日文名都空的跳过。性别没标的也返回，由调用方决定（只进同番屏蔽，不上榜）。"""
    out = []
    for cid, role in sorted(appearances(bid), key=lambda a: int(a[0])):
        row = char(cid)
        if role in ("主角", "配角") and row and (row["name_cn"] or row["name_jp"]):
            out.append((cid, role, row))
    return out


def fragment_block(bid) -> frozenset[str]:
    """这部番所属 IP 的片段黑名单（tuning.json name_rules 里这个 IP 的 fragment_block，小写）。没有返回空集。"""
    return frozenset(str(w).strip().lower() for _ip, rule in anime_rules(bid)
                     for w in (rule.get("fragment_block") or []) if str(w).strip())


def anime_rules(bid) -> list[tuple[str, dict]]:
    """这部番套得上的灰名单/系数规则 [(IP 名, 规则)]：tuning.json name_rules 里键等于这部番所属 IP 中文名的那条。没有返回空。"""
    b = _bid(bid)
    if not b:
        return []
    data = _load()
    rec = data["ips"].get(data["ip_of"].get(b)) or {}
    ip_name = str(rec.get("name_cn") or "").strip()
    rules = manual_lists.tuning().name_rules
    return [(ip_name, rules[ip_name])] if ip_name and ip_name in rules else []


def ip_of(bid: int | None) -> str | None:
    """这部番的 IP（anime.ip_id）。按 bgm_id 取，没有返回 None。"""
    bid = _bid(bid)
    return _load()["ip_of"].get(bid) if bid else None


def _alias_names(row: dict | None) -> tuple[str, tuple[str, ...]] | None:
    """(搜索名, 别名)。没有中文名的角色不参与屏蔽。搜索名只留分隔符前面的一截。别名不切，只去掉和搜索名相同的。"""
    name = split_char_family_name(str((row or {}).get("name_cn") or "").strip())
    if not name:
        return None
    aliases: list[str] = []
    for raw in (row or {}).get("aliases") or []:
        text = str(raw).strip()
        if text and text != name and text not in aliases:
            aliases.append(text)
    return name, tuple(aliases)


def char_fixed_aliases(cid) -> tuple[str, ...]:
    """这个角色自己的别名，只读 character.aliases。没有这个角色、或别名为空时返回空。"""
    named = _alias_names(char(cid))
    return named[1] if named else ()


def _expand_ban_pool(ips: set[str]) -> set[str]:
    """季里踩到 settled.json ban_pool_groups 的任何一部，整组 IP 都算进屏蔽池。组与组不相交，扫一遍即可。"""
    expanded = set(ips)
    for group in manual_lists.settled().ban_pool_groups:
        grouped = set(group)
        if expanded & grouped:
            expanded |= grouped
    return expanded


def _cast_cids(data: dict, bids: list[int], *, share_ban: bool = False) -> list[int]:
    """这些番所属 IP 上的全部角色，再加上出场表里的角色（归属可能不在这个 IP）。
    share_ban 时把同组 IP 的角色一并算进屏蔽池。"""
    ips = {data["ip_of"].get(bid) for bid in bids}
    ips.discard(None)
    if share_ban:
        ips = _expand_ban_pool(ips)
    cids = [cid for cid, row in data["chars"].items() if row["ip_id"] in ips]
    for bid in bids:
        cids.extend(cid for cid, _role in data["apps"].get(bid, []))
    return cids


def _cast_map(data: dict, cids: list[int]) -> dict[str, tuple[str, ...]]:
    out: dict[str, list[str]] = {}
    seen: set[int] = set()
    for cid in cids:
        if cid in seen:
            continue
        seen.add(cid)
        named = _alias_names(data["chars"].get(cid))
        if not named:
            continue
        name, aliases = named
        bucket = out.setdefault(name, [])
        for alias in aliases:
            if alias not in bucket:
                bucket.append(alias)
    return {name: tuple(aliases) for name, aliases in out.items()}


def ip_char_aliases(bid: int | None) -> dict[str, tuple[str, ...]]:
    """一部番的同 IP 角色 {搜索名: (别名, ...)}，不限这季有没有出场。同框衰减用。"""
    bid = _bid(bid)
    if not bid:
        return {}
    data = _load()
    return _cast_map(data, _cast_cids(data, [bid]))


def season_cast(bids) -> dict[str, tuple[str, ...]]:
    """一季屏蔽池里的角色 {搜索名: (别名, ...)}：这些番所属 IP 的全部角色，外加出场表里的角色。
    IP 落在 settled.json ban_pool_groups 里时，整组角色一起进池。"""
    data = _load()
    clean = [bid for raw in bids if (bid := _bid(raw))]
    return _cast_map(data, _cast_cids(data, clean, share_ban=True))


def season_work_names(bids) -> list[str]:
    """这一季各番所属 IP，以及共用禁用池同组 IP 的番剧官名和别名。

    官名含各季条目的中文名和 IP 中文名，别名是 ip.aliases。只扩屏蔽，搜索名不合并。
    """
    data = _load()
    clean = [bid for raw in bids if (bid := _bid(raw))]
    ips = {data["ip_of"].get(bid) for bid in clean}
    ips.discard(None)
    ips = _expand_ban_pool(ips)
    names: list[str] = []
    seen: set[str] = set()

    def add(text) -> None:
        text = str(text or "").strip()
        if text and text not in seen:
            seen.add(text)
            names.append(text)

    for bid, ip in data["ip_of"].items():
        if ip in ips:
            add(data["titles"].get(bid))
    for ip in ips:
        rec = data["ips"].get(ip) or {}
        add(rec.get("name_cn"))
        for alias in rec.get("aliases") or []:
            add(alias)
    return names


def ip_cn_and_aliases(bid: int | None) -> tuple[str, list[str]]:
    """(ip.name_cn, ip.aliases)。日文名不返回：不展示、也不拿去搜索。没有 IP 时 ("", [])。"""
    bid = _bid(bid)
    if not bid:
        return "", []
    data = _load()
    ip = data["ip_of"].get(bid)
    rec = data.get("ips", {}).get(ip) if ip else None
    if not rec:
        return "", []
    cn = str(rec.get("name_cn") or "").strip()
    aliases: list[str] = []
    seen = {cn} if cn else set()
    for name in rec.get("aliases") or []:
        text = str(name).strip()
        if text and text not in seen:
            seen.add(text)
            aliases.append(text)
    return cn, aliases


def ip_search_names(bid: int | None) -> list[str]:
    """搜索用的 IP 名（热度榜、单番热度都按 IP 搜，不按单季番名）：[ip.name_cn, *ip.aliases]，去空去重。
    不含 name_jp。没有 IP 或中文名、别名都空时返回空，调用方退回番名。"""
    cn, aliases = ip_cn_and_aliases(bid)
    return ([cn] if cn else []) + aliases


def ban_label(status: str) -> str:
    """页面徽章文案。soft 是视频下架，hard 是搜索词屏蔽，其余返回空。字在 config.BAN_LABEL_TAKEDOWN / BAN_LABEL_BLOCKED。"""
    if status == "soft":
        return config.BAN_LABEL_TAKEDOWN
    if status == "hard":
        return config.BAN_LABEL_BLOCKED
    return ""


def ban_status_by_name(name: str) -> str:
    """按番名（anime.name_cn）查屏蔽档位：none / soft（视频下架）/ hard（搜索词屏蔽）。查不到当 none。"""
    text = str(name or "").strip()
    if not text:
        return "none"
    rows = db.query("select bgm_id from anime where name_cn=? limit 1", (text,), str(DB), rows=False)
    return manual_lists.ban_status(rows[0][0]) if rows else "none"


_NAME_SEG_RE = re.compile("[" + re.escape("".join(sorted(set(_CHAR_NAME_CUTS) | set(_MIDDLE_DOTS) | set("）)")))) + "]")


def name_segments(text: str) -> list[str]:
    """名字按分隔符（·・/（：& 等，含各种间隔号）切开的每一段，单字也留（特拉法尔加·罗 → 特拉法尔加、罗）。"""
    return [seg.strip() for seg in _NAME_SEG_RE.split(str(text or "")) if seg.strip()]


def _char_row(cid) -> dict:
    try:
        return _load()["chars"].get(int(cid)) or {} if cid else {}
    except (TypeError, ValueError):
        return {}


def _pool_names(bids, aliases: bool = True) -> list[tuple[int, str, str]]:
    """屏蔽池（这些番所属 IP + ban_pool_groups 同组 IP + 出场表）每个角色的 (角色 id, IP, 名字)。
    aliases=True 官名和 character.aliases 都给；False 只给官名（name_cn）。"""
    data = _load()
    clean = [bid for raw in bids if (bid := _bid(raw))]
    out: list[tuple[int, str, str]] = []
    for cid in set(_cast_cids(data, clean, share_ban=True)):
        row = data["chars"].get(cid) or {}
        for text in (row.get("name_cn"), *((row.get("aliases") or []) if aliases else [])):
            if text := str(text or "").strip():
                out.append((cid, row.get("ip_id") or "", text))
    return out


def season_mining_ban_names(bids) -> set[str]:
    """挖别名专用（不影响搜索）：屏蔽池角色官名和别名按分隔符切开的每一段（含单字）。
    声优不在这里，手写在 tuning.json alias_blocklist「声优 / 制作组」。"""
    return {seg for _cid, _ip, text in _pool_names(bids) for seg in name_segments(text)}


def season_pool_char_names(bids) -> list[tuple[int, str, str]]:
    """屏蔽池角色的 (角色 id, IP, 官名)，整段不切，不含别名。给挖别名的片段规则（同ip角色简称）用。"""
    return _pool_names(bids, aliases=False)


def char_full_name(cid) -> str:
    """库里的完整中文官名（不切分隔符）。没有返回空。"""
    return str(_char_row(cid).get("name_cn") or "")


def char_pool_ips(cid) -> set[str]:
    """角色所属 IP，加上 settled.json ban_pool_groups 里同组的 IP。片段规则只在这个范围里比。"""
    ip = _char_row(cid).get("ip_id")
    return _expand_ban_pool({ip}) if ip else set()
