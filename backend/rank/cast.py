"""角色与目录装配：角色对象、从库里的出场表造出每部番的角色、搜索词，以及一轮的榜单对象 RankBoard。"""
from __future__ import annotations

from backend.lib import common
from backend.rank import names_db
from backend.lib.common import (
    clean_anime_title,
    CommonNames,
    global_clean,
    match_key,
    split_char_family_name,
    strip_search_marks,
)


_warned_genderless: set[tuple] = set()   # 没标性别的主角/配角，每个进程只提醒一次


def bind_anime_search_term(data: dict) -> None:
    """这一部番用初筛胜出的词去拼角色搜索。"""
    term = data.get("fast_term") or data.get("search_name") or ""
    if not term:
        return
    data["anime_term"] = term
    for char in data.get("chars", []):
        char.anime_term = term
        char.joint_keyword = f"{term} {char.official_name}".strip()


def apply_winning_search_term(anime_catalog: dict) -> None:
    """拼接搜索用初筛热度最高的那个名字。"""
    for data in anime_catalog.values():
        bind_anime_search_term(data)


def start_of(anime_name: str, data: dict | None = None, catalog: dict | None = None) -> str:
    """开播日（库里 start_date）。先看传进来的这部番，没有再去这一轮的目录（catalog）里找。"""
    if data is not None and data.get("start_date"):
        return str(data["start_date"])
    return str(((catalog or {}).get(anime_name) or {}).get("start_date") or "")


class Character:
    def __init__(
        self,
        name: str,
        gender: str,
        anime_name: str,
        role: str = "",
        order_index: int = 999,
        is_graylisted: bool = False,
        anime_term: str = "",
        anime_aliases: list[str] | None = None,
        bgm_id: int | None = None,
        char_id: int | None = None,
    ):
        self.bgm_id = bgm_id                              # 这部番的 bgm_id
        self.char_id = char_id                            # Bangumi 角色 id，别名只读这一行的 character.aliases
        self.anime_aliases = list(anime_aliases or [])   # 这部番的其余搜索名（本轮常用名，或 IP 的 aliases）
        self.official_name = name
        self.name_clean = global_clean(self.official_name)
        self.gender = gender
        self.anime_name = anime_name
        self.role = role
        self.order_index = order_index
        self.aliases = [self.official_name]
        self.score = 0.0
        self.valid_videos = 0
        self.weighted_videos: list[tuple[dict, float]] = []
        self.anime_char_rules: list[str] = []
        self.is_graylisted = is_graylisted
        self.anime_term = anime_term
        self.joint_keyword = f"{anime_term} {self.official_name}".strip() if anime_term else self.official_name


def is_char_graylisted(char: Character) -> bool:
    """灰名单：≤2 字名，或这部番所属 IP 在 name_rules 里 joint 写了的名字。只对写了的 IP 生效。"""
    return char.is_graylisted or common.is_joint_name(char.official_name, char.anime_name, char.bgm_id)


def load_anime_catalog(data: list[dict], titles: set[str], common_names: CommonNames) -> tuple[dict, list[list[str]]]:
    """把勾上的番（titles）装配成排名用的目录。返回 (目录, 本季番名键)。"""
    allowed = titles
    anime_catalog = {}
    for item in data:
        full_title = item.get("title_cn") or item.get("title_jp")
        if not full_title or full_title not in allowed:
            continue
        if not item.get("start_date"):   # 还没定开播日（库里 start_date 为空）：没有时间窗，不参与计算
            print(f"[目录] {full_title} 没有开播日，跳过", flush=True)
            continue
        # 主搜索词是 IP 中文名，别名是这一轮的常用名（默认同库里的 aliases，网页上可删减）。日文名不搜。
        # 没有 IP 中文名时才退回清洗后的番名。IP 名人工维护干净，只去标点不再自动洗。
        bid = item.get("bangumi_id")
        cn, db_aliases = names_db.ip_cn_and_aliases(bid)
        alias_src = common_names[full_title] if full_title in common_names else db_aliases
        if cn:
            search_title = strip_search_marks(cn) or cn
        else:
            search_title = strip_search_marks(clean_anime_title(full_title) or full_title) or full_title
        aliases = []
        seen_keys = {global_clean(search_title)}
        for extra in alias_src:
            key = global_clean(extra)
            if key and key not in seen_keys:
                seen_keys.add(key)
                aliases.append(extra)
        anime_term = search_title
        chars: list[Character] = []
        genderless: set[str] = set()
        # 角色池只读库：这部番在出场表里的主角/配角（闲角、客串多是「女学生」这类通用名，进榜只会污染）。
        # 名字用库里的中文名，没有退回日文名；搜索词和榜单名都只留分隔符前面的一截。
        for idx, (cid, role, dbc) in enumerate(names_db.lead_cast(bid)):
            raw_name = dbc["name_cn"] or dbc["name_jp"]
            char_name = split_char_family_name(raw_name)
            if not char_name:
                continue
            gender = dbc["gender"]
            if gender not in ("男", "女"):
                # 没标性别：不参与排榜，但仍是同番角色，参与同番屏蔽
                genderless.add(global_clean(char_name))
                if (bid, char_name) not in _warned_genderless:
                    _warned_genderless.add((bid, char_name))
                    print(f"[警告] {full_title} 的{role} {char_name}({cid}) 没标性别，不上角色榜", flush=True)
                continue
            is_gray = common.is_joint_name(char_name, full_title, bid)
            chars.append(
                Character(
                    char_name,
                    gender,
                    full_title,
                    role,
                    order_index=idx,
                    is_graylisted=is_gray,
                    anime_term=search_title,   # 初筛后换成胜出的搜索词（bind_anime_search_term）
                    anime_aliases=aliases,
                    bgm_id=bid,
                    char_id=cid,
                )
            )

        for c in chars:
            c.extra_cast_lower = genderless
        refresh_character_group(chars)

        anime_catalog[full_title] = {
            "display_name": full_title,
            "bgm_id": bid,
            "search_name": search_title,
            "aliases": aliases,
            "anime_term": anime_term,
            "chars": chars,
            "main_char_names": {c.official_name for c in chars},
            "start_date": item.get("start_date") or "",
            "fast_term": "",
        }
    return anime_catalog, season_anime_keys(anime_catalog)


def season_anime_keys(catalog: dict) -> list[list[str]]:
    """本季所有番的名字键，用来把同时挂了几部番 tag 的视频热度均分。
    搜索词一样的（同 IP 同季，比如 TV + 剧场版都用 IP 名搜）只算一份，不然同一个 tag 会被当成两部番把热度对半分。"""
    keys: list[list[str]] = []
    for data in catalog.values():
        names = [data.get("search_name") or "", *(data.get("aliases") or [])]
        norms = sorted({k for n in names if (k := match_key(n)) and len(k) >= 2})
        if norms and norms not in keys:
            keys.append(norms)
    return keys


def fixed_aliases(char: Character) -> list[str]:
    """这一轮拿去搜的手动别名。网页改过就用改过的；没改过读 character.aliases。不含官名，不限个数，不按分隔符切开。"""
    custom = getattr(char, "round_aliases", None)
    src = custom if custom is not None else names_db.char_fixed_aliases(char.char_id)
    out: list[str] = []
    for raw in src:
        text = str(raw).strip()
        if text and text != char.official_name and text not in out:
            out.append(text)
    return out


def apply_round_char_picks(catalog: dict, picks: dict | None) -> None:
    """网页这一轮的角色勾选和别名。picks 为 None：没提交角色勾选，全部照旧算，别名读库。

    取消勾选的仍留在目录里（同框、屏蔽照常），只是不进精排。别名只这一轮有效，不写库。
    """
    if picks is None:
        return
    for data in catalog.values():
        for char in data.get("chars") or []:
            if not char.bgm_id or not char.char_id:
                continue
            hit = picks.get((int(char.bgm_id), int(char.char_id)))
            if hit is None:
                continue
            char.compute = bool(hit[0])
            char.round_aliases = tuple(hit[1])


def char_anime_keys(char: Character) -> list[str]:
    keys = getattr(char, "_anime_keys", None)
    if keys is None:
        names = [char.anime_name, getattr(char, "anime_term", "") or "", *char.anime_aliases]
        keys = sorted({k for n in names if (k := match_key(n)) and len(k) >= 2}, key=len, reverse=True)
        char._anime_keys = keys
    return keys


def char_alias_map_for(char: "Character") -> dict[str, tuple[str, ...]]:
    """同框衰减用的同 IP 角色 {搜索名: (别名, ...)}，不限这季出场。挖别名的屏蔽不走这里。"""
    return names_db.ip_char_aliases(char.bgm_id)


def refresh_character_group(chars: list[Character]) -> None:
    """同框衰减用的名字：这季出场的角色、没标性别的，以及同一 IP 里这季没出场的官名。"""
    if not chars:
        return
    amap = char_alias_map_for(chars[0])
    cleans = [c.name_clean for c in chars]
    extra = set().union(*(getattr(c, "extra_cast_lower", set()) for c in chars))
    rules = list(dict.fromkeys([*cleans, *extra, *(global_clean(n) for n in amap if global_clean(n))]))
    for c in chars:
        c.extra_cast_lower = extra
        c.anime_char_rules = rules


class RankBoard:
    """一轮的榜单。每个 RankRun 自己一个。"""

    def __init__(self) -> None:
        self.catalog = None
        self.animes: list[tuple] = []
        self.males: list[tuple] = []
        self.females: list[tuple] = []
        self.chars: dict[tuple[str, str], Character] = {}
        self.all_cast: list[Character] = []  # 本季所有番（含没深搜的）的全部角色，跨番屏蔽用


def same_anime_chars(board: RankBoard, char: Character) -> list[Character]:
    return sorted(
        (other for other in board.chars.values() if other.anime_name == char.anime_name),
        key=lambda other: other.order_index,
    )
