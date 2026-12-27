from __future__ import annotations

import argparse
import asyncio
import re
from difflib import SequenceMatcher
from html import unescape

from backend.lib import timeutil

from .client import BiliSearchClient
from .models import AliasProfile, AnimeTarget
from .scoring import normalize
from .store import HeatStore


def _similar(a: str, b: str) -> bool:
    a, b = normalize(a), normalize(b)
    return bool(a and b and (b in a or SequenceMatcher(None, a, b).ratio() >= 0.8))


def _plain(value: str) -> str:
    return unescape(re.sub("<[^>]+>", "", value)).strip() if isinstance(value, str) else ""


class AliasResolver:
    def __init__(self, store: HeatStore | None = None, client: BiliSearchClient | None = None,
                 *, db_path=None):
        self.store = store or HeatStore(db_path=db_path)
        self.client = client or BiliSearchClient()

    async def resolve(self, target: AnimeTarget, *, force: bool = False) -> AliasProfile:
        key = f"anime:{target.anime_id}"
        old = self.store.get_alias_profile(key)
        blocked = self.store.denied_terms(target.ip_id, target.anime_id)
        denied = {normalize(term) for term in blocked}
        if old and not force and old.primary_source != "db" and normalize(old.primary_name) not in denied:
            return old
        old = old or self.store.get_alias_profile(f"ip:{target.ip_id}")
        jp = target.name_jp
        primary = old.primary_name if old else target.title
        source = old.primary_source if old else "db"
        sid = old.bili_season_id if old else None
        manual = old.manual_aliases if old else ()
        if normalize(primary) in denied:
            primary, source = target.title, "db"
        if normalize(jp) and source != "manual":
            media = await self.client.search_bangumi_media(
                jp, is_movie=target.anime_type.lower() in ("剧场版", "movie"))
            for row in media:
                title = _plain(row.get("title"))
                if not title or "中配" in title or normalize(title) in denied:
                    continue
                names = [title, _plain(row.get("org_title")), _plain(row.get("original_title")),
                         _plain(row.get("jp_title"))]
                if (any(_similar(n, jp) for n in names) or _similar(title, target.title)
                        or normalize(jp) in normalize(str(row.get("alias", "")))):
                    primary, source = title, "bili"
                    raw_id = str(row.get("season_id") or "")
                    sid = int(raw_id) if raw_id.isdecimal() and len(raw_id) <= 18 else None
                    break
        # A redirect or search suggestion alone does not justify another query.
        # Leave secondary names to the catalog's reviewed alias list.
        profile = AliasProfile(target.ip_id, target.anime_id, jp, primary, source,
                               (), manual, blocked, sid, timeutil.iso())
        if old and normalize(old.primary_name) not in denied and primary == old.primary_name and sid == old.bili_season_id:
            return old
        if source != "bili":
            return profile
        return self.store.save_resolved_profile(profile)


async def _main() -> None:
    parser = argparse.ArgumentParser()
    parser.add_argument("--db-path")
    parser.add_argument("--season", required=True)
    parser.add_argument("--limit", type=int)
    parser.add_argument("--force", action="store_true")
    args = parser.parse_args()
    async with BiliSearchClient() as client:
        await _sync(AliasResolver(client=client, db_path=args.db_path), args)


async def _sync(resolver: AliasResolver, args) -> None:
    failures = 0
    for target in resolver.store.load_season_targets(args.season)[:args.limit]:
        try:
            profile = await resolver.resolve(target, force=args.force)
            print(target.anime_id, profile.primary_name, profile.auto_aliases)
        except Exception as exc:
            failures += 1
            print(target.anime_id, target.title, str(exc))
    if failures:
        raise SystemExit(f"{failures} 部作品解析失败")


if __name__ == "__main__":
    asyncio.run(_main())
