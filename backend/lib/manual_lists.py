"""读手工名单。两份文件分开缓存，谁改了只重读谁。

data/settled.json（不常改）：共用禁用池、热度人工口径、台词禁入、受限 IP（restricted_ips，见 rank/restricted_anime.py）。
data/tuning.json（常改）：灰名单与系数（name_rules）、屏蔽词（alias_blocklist）、彩蛋角色（easter_chars）、视频下架（ban_takedown）、搜索词屏蔽（ban_blocked）。
各段的含义见文件里每段的「说明」。
屏蔽词 patterns 存为正则字符串列表，加载时去空白拼成一个 (a|b|…) 忽略大小写编译。
"""
from __future__ import annotations

import json
import os
import re
import threading

from backend.lib.db import SETTLED_JSON as SETTLED
from backend.lib.db import TUNING_JSON as TUNING
from backend.lib.db import ensure_parent

TUNING_KEYS = ("name_rules", "alias_blocklist", "easter_chars", "ban_takedown", "ban_blocked")   # 常改，在 tuning.json

_mu = threading.Lock()
_settled_cache: tuple[int, "Settled"] | None = None
_tuning_cache: tuple[int, "Tuning"] | None = None

# 手改时的折行：短数组能放进一行就保持一行；再长就拆开。
_LINE = 120
_RECORD = 160       # 规则表里的小对象（灰名单一条）不超过这个就保持一行
_NUMS_PER_LINE = 8  # 纯数字列表，一行几个


class Settled:
    """settled.json。doc 是去掉顶层说明后的原文，体检用。"""

    def __init__(self, doc: dict) -> None:
        self.doc = doc
        self.ban_pool_groups = tuple(tuple(x["ip_id"] for x in g) for g in doc["ban_pool_groups"]["groups"])
        ho = doc["bili_heat_overrides"]
        self.bili_banned = {int(k): v for k, v in ho["banned"].items()}
        self.restricted_ips = frozenset(str(v) for v in _items(doc, "restricted_ips"))   # ip_id：这些 IP 的全部番都是受限番剧
        # bgm_id → 借用评分的 bgm_id：refresh_entries 刷 bgm_score / bgm_votes 时用来源番的值（本番 Bangumi 几乎没人单独评分）
        self.bgm_score_from = {int(a): int(b) for a, b in _items(doc, "bgm_score_from")}
        # bgm_id → 人工定的开播日（先行配信整季提前放出的番）：refresh_entries 刷 start_date 时用它，不用 Bangumi 的
        self.start_date_fixed = {int(a): str(d) for a, d in _items(doc, "start_date_fixed")}



def _items(doc: dict, key: str) -> list:
    """settled.json 名单段（{说明, items: {给人看的名字: id}}）的 id 列表。段缺了直接报错。"""
    return list(doc[key]["items"].values())


class Tuning:
    """tuning.json。doc 是去掉顶层说明后的原文。"""

    def __init__(self, doc: dict) -> None:
        self.doc = doc
        self.name_rules: dict[str, dict] = doc["name_rules"]["rules"]   # 键是 IP 名（ip.name_cn），整个 IP 生效
        bl = doc["alias_blocklist"]
        pats = [re.sub(r"\s+", "", p) for group in bl["patterns"].values() for p in group]
        self.alias_patterns = re.compile("(" + "|".join(pats) + ")", re.IGNORECASE)
        exact_words = _exact_words(bl["exact"])
        self.alias_exact = frozenset(exact_words)
        self.alias_exact_lower = frozenset(w.lower() for w in self.alias_exact)
        self.easter_chars = _easter_rows(doc["easter_chars"]["items"])
        soft = _ban_ids(doc["ban_takedown"]["items"])
        hard = _ban_ids(doc["ban_blocked"]["items"])
        both = soft & hard
        if both:
            raise ValueError(f"tuning.json 视频下架和搜索词屏蔽里重复的番：{sorted(both)}")
        self.ban_anime = {**{b: "soft" for b in soft}, **{b: "hard" for b in hard}}


def _read(path: str) -> dict:
    with open(path, encoding="utf-8") as f:
        return json.load(f)


def _body(doc: dict) -> dict:
    return {k: v for k, v in doc.items() if k != "说明"}


def _read_settled() -> dict:
    doc = _read(SETTLED)
    overlap = [k for k in TUNING_KEYS if k in doc]
    if overlap:
        raise ValueError(f"settled.json 不应再含这些段（它们在 tuning.json）：{overlap}")
    return _body(doc)


def _read_tuning() -> dict:
    doc = _read(TUNING)
    missing = [k for k in TUNING_KEYS if k not in doc]
    if missing:
        raise ValueError(f"tuning.json 缺段：{missing}")
    return _body(doc)


def settled() -> Settled:
    """不常改的那份。只有 settled.json 改了才重读。"""
    global _settled_cache
    stamp = os.stat(SETTLED).st_mtime_ns
    with _mu:
        if _settled_cache is None or _settled_cache[0] != stamp:
            _settled_cache = (stamp, Settled(_read_settled()))
        return _settled_cache[1]


def tuning() -> Tuning:
    """常改的那份。只有 tuning.json 改了才重读。"""
    global _tuning_cache
    stamp = os.stat(TUNING).st_mtime_ns
    with _mu:
        if _tuning_cache is None or _tuning_cache[0] != stamp:
            _tuning_cache = (stamp, Tuning(_read_tuning()))
        return _tuning_cache[1]


def _exact_words(exact) -> list[str]:
    """exact 可以是词列表，或按主题分组的 {组名: [词]}。分组只方便手改，加载时拼在一起。"""
    if isinstance(exact, dict):
        return [str(w) for group in exact.values() for w in group]
    if isinstance(exact, list):
        return [str(w) for w in exact]
    raise ValueError("alias_blocklist.exact 应是分组或词列表")


def _easter_rows(items) -> list[dict]:
    """彩蛋按作品分组：{作品: [{charId, name, ip?}]}。没写 ip 时用组名。仍返回一行一个角色。"""
    if isinstance(items, list):
        return list(items)
    if not isinstance(items, dict):
        raise ValueError("easter_chars.items 应是按作品分组")
    rows = []
    for group, people in items.items():
        for row in people:
            ip = row.get("ip")
            if not ip:
                ip = [group]
            elif isinstance(ip, str):
                ip = [ip]
            rows.append({
                "charId": int(row["charId"]),
                "name": str(row.get("name") or "").strip(),
                "ip": [str(x).strip() for x in ip if str(x).strip()],
            })
    return rows


def _ban_ids(items) -> set[int]:
    """视频下架 / 搜索词屏蔽：{作品名: [bgm_id, ...]}。"""
    if not isinstance(items, dict):
        raise ValueError("屏蔽表应是 {作品名: [bgm_id, ...]}")
    found: list[int] = []
    for ids in items.values():
        if not isinstance(ids, list):
            raise ValueError("屏蔽表的值应是 bgm_id 列表")
        found.extend(int(x) for x in ids)
    dup = sorted({x for x in found if found.count(x) > 1})
    if dup:
        raise ValueError(f"屏蔽表里重复的 bgm_id：{dup}")
    return set(found)


def ban_status(bgm_id) -> str:
    """按番剧查屏蔽档位：none / soft（视频下架）/ hard（搜索词屏蔽）。没标为 none。"""
    try:
        return tuning().ban_anime.get(int(bgm_id), "none")
    except (TypeError, ValueError):
        return "none"

def write(doc: dict) -> None:
    """整份写回 settled.json。灰名单、屏蔽词、彩蛋在 tuning.json，不要从这里写。"""
    bad = [k for k in TUNING_KEYS if k in doc]
    if bad:
        raise ValueError(f"这些段在 tuning.json，不要写入 settled.json：{bad}")
    _atomic(SETTLED, doc)


def _atomic(path: str, doc: dict) -> None:
    tmp = ensure_parent(path) + ".tmp"
    with open(tmp, "w", encoding="utf-8", newline="\n") as f:
        f.write(dumps(doc) + "\n")
    os.replace(tmp, path)


def _compact(v) -> str:
    return json.dumps(v, ensure_ascii=False)


def _scalar(v) -> bool:
    return v is None or isinstance(v, (str, int, float, bool))


def _num(v) -> bool:
    return isinstance(v, (int, float)) and not isinstance(v, bool)


def _needs_break(v) -> bool:
    """这个值要不要拆成多行。短字段保持一行，超长的词表和数字表按行折。"""
    if _scalar(v) or v == [] or v == {}:
        return False
    if isinstance(v, list):
        if all(_scalar(x) for x in v):
            return len(_compact(v)) > _LINE
        return True
    if isinstance(v, dict):
        return any(_needs_break(x) for x in v.values()) or len(_compact(v)) > _RECORD
    return True


def _wrap_pieces(pieces: list[str], width: int = _LINE) -> list[str]:
    """短词若干个排一行；单个词本身超长就独占一行。"""
    rows: list[str] = []
    cur: list[str] = []
    cur_len = 0
    for piece in pieces:
        extra = len(piece) if not cur else len(piece) + 2
        if cur and cur_len + extra > width:
            rows.append(", ".join(cur))
            cur, cur_len = [piece], len(piece)
        else:
            cur.append(piece)
            cur_len += extra
    if cur:
        rows.append(", ".join(cur))
    return rows


def _block(lines: list[str], ind: int, open_: str, close: str) -> str:
    pad = " " * (ind + 2)
    body = ",\n".join(pad + s for s in lines)
    return open_ + "\n" + body + "\n" + (" " * ind) + close


def _expand_list(v: list, ind: int) -> str:
    if v and all(_num(x) for x in v):
        rows = [
            ", ".join(_compact(x) for x in v[i:i + _NUMS_PER_LINE])
            for i in range(0, len(v), _NUMS_PER_LINE)
        ]
        return _block(rows, ind, "[", "]")
    # 榜单行、IP、彩蛋：一条记录一行，不因为名字长被拆成好几行。
    if v and all(isinstance(x, dict) for x in v):
        return _block([_compact(x) for x in v], ind, "[", "]")
    if v and all(_scalar(x) for x in v):
        # 说明、字段注释一行一条；短词才折到同一行。
        prose = any(isinstance(x, str) and (x[:1].isspace() or "。" in x) for x in v)
        pieces = [_compact(x) for x in v]
        return _block(pieces if prose else _wrap_pieces(pieces), ind, "[", "]")
    return _block([dumps(x, ind + 2) for x in v], ind, "[", "]")


def dumps(v, ind: int = 0) -> str:
    """手改 JSON 的排版。同一类数据始终同一种样子。"""
    if _scalar(v):
        return _compact(v)
    if isinstance(v, list):
        if not v or not _needs_break(v):
            return _compact(v)
        return _expand_list(v, ind)
    if isinstance(v, dict):
        if not v or not _needs_break(v):
            return _compact(v)
        lines = [f"{json.dumps(k, ensure_ascii=False)}: {dumps(x, ind + 2)}" for k, x in v.items()]
        return _block(lines, ind, "{", "}")
    return _compact(v)
