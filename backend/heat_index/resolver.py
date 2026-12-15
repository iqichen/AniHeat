"""从只读目录建立一次映射，可在全量导入中复用。"""
from __future__ import annotations

from collections import defaultdict

from backend.lib import common, db
from backend.rank.names_db import _alias_list

from .schema import season_key


class Resolver:
    def __init__(self, anime_db=None):
        self.ip_of = {}
        self.titles = defaultdict(set)
        self.characters = {}
        self.cast = defaultdict(set)
        with db.read_only(anime_db or db.ANIME_DB) as con:
            con.execute("BEGIN")
            self.ips = {
                ip: (cn, jp, *_alias_list(aliases))
                for ip, cn, jp, aliases in con.execute(
                    "SELECT ip_id, name_cn, name_jp, aliases FROM ip"
                )
            }
            for bid, ip, season, cn, jp in con.execute(
                "SELECT bgm_id, ip_id, season, name_cn, name_jp FROM anime"
            ):
                self.ip_of[bid] = ip
                for title in (cn, jp):
                    key = common.global_clean(title)
                    if key and season:
                        self.titles[season_key(season), key].add(bid)

            for cid, cn, jp, aliases in con.execute(
                "SELECT bgm_char_id, name_cn, name_jp, aliases FROM character"
            ):
                names = {common.global_clean(n) for n in (cn, jp)}
                short = {common.global_clean(common.split_char_family_name(n)) for n in (cn, jp)}
                other = {common.global_clean(n) for n in _alias_list(aliases)}
                self.characters[cid] = (names - {""}, (short | other) - {""})
            for bid, cid in con.execute("SELECT bgm_id, bgm_char_id FROM appearance"):
                if cid in self.characters:
                    self.cast[bid].add(cid)

    def resolve_anime(self, season, title_raw, bgm_id=None):
        if bgm_id:
            bid = int(bgm_id)
            # 目录缺项也保留源文件 ID，不能按名字换成另一部。
            status = "exact" if bid in self.ip_of else "unresolved"
            return bid, self.ip_of.get(bid), status
        ids = self.titles.get((season_key(season), common.global_clean(title_raw)))
        if not ids:
            return None, None, "unresolved"
        if len(ids) != 1:
            return None, None, "ambiguous"
        bid = next(iter(ids))
        return bid, self.ip_of[bid], "exact"

    def resolve_char(self, season, char_raw, anime_raw, board_titles=None):
        """本榜标题优先。不同番即便同属一个 IP 也不共享角色池。"""
        matches = (board_titles or {}).get(common.global_clean(anime_raw))
        if matches:
            if len(matches) != 1:
                return None, None, None, "ambiguous"
            bid, ip, status = next(iter(matches))
        else:
            bid, ip, status = self.resolve_anime(season, anime_raw)
        if status != "exact":
            return None, bid, ip, status

        key = common.global_clean(char_raw)
        candidates = {}
        for cid in self.cast.get(bid, ()):
            names, aliases = self.characters[cid]
            if key in names:
                candidates[cid] = "exact"
            elif key in aliases:
                candidates[cid] = "alias"
        if len(candidates) == 1:
            cid, status = next(iter(candidates.items()))
            return cid, bid, ip, status
        return None, bid, ip, "ambiguous" if candidates else "unresolved"
