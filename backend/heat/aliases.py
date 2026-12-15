from __future__ import annotations

import argparse
import asyncio
import re
from difflib import SequenceMatcher
from html import unescape
from time import monotonic

from backend.lib import timeutil

from .client import BiliSearchClient
from .models import AliasProfile, AnimeTarget
from .scoring import normalize
from .store import HeatStore

_WIKI = "https://zh.moegirl.org.cn/api.php"
_NOISE = re.compile(r"角色|漫画|轻小说|中学校|剧场版|列表|消歧义|模板|分类|[ぁ-ヿ가-힣]|[:：()（）]")


def _similar(a: str, b: str) -> bool:
    a, b = normalize(a), normalize(b)
    return bool(a and b and (b in a or SequenceMatcher(None, a, b).ratio() >= 0.8))


def _plain(value: str) -> str:
    return unescape(re.sub("<[^>]+>", "", value)).strip() if isinstance(value, str) else ""


class AliasResolver:
    def __init__(self, store: HeatStore | None = None, client: BiliSearchClient | None = None,
                 *, db_path=None, index_db=None):
        self.store = store or HeatStore(db_path=db_path, index_db=index_db)
        self.client = client or BiliSearchClient()
        self._lock = asyncio.Lock()
        self._next = 0.0

    async def _wiki(self, **params):
        async with self._lock:
            await asyncio.sleep(max(0, self._next - monotonic()))
            self._next = monotonic() + 1
        return await self.client.get_json(_WIKI, dict(params, format="json"))

    async def _redirects(self, name_jp: str) -> tuple[str | None, list[str]]:
        results = await self._wiki(action="opensearch", search=name_jp, limit=5)
        if not isinstance(results, list) or len(results) < 2 or not isinstance(results[1], list):
            raise RuntimeError("萌娘百科 opensearch 返回异常")
        for title in results[1]:
            intro = await self._wiki(action="query", titles=title, prop="extracts",
                                     exintro=1, explaintext=1, redirects=1)
            for page in intro.get("query", {}).get("pages", {}).values():
                if normalize(name_jp) not in normalize(page.get("extract", "")):
                    continue
                canonical = str(page.get("title") or title).strip()
                links = await self._wiki(action="query", titles=canonical,
                                         prop="redirects", rdlimit=50)
                reds = [r["title"].strip() for p in links.get("query", {}).get("pages", {}).values()
                        for r in p.get("redirects", []) if r.get("ns", 0) == 0]
                return canonical, reds
        return None, []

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
        moe_title, candidates = await self._redirects(jp) if normalize(jp) else (None, [])
        if (source not in ("manual", "bili") and moe_title and normalize(moe_title) not in denied
                and not _NOISE.search(moe_title)):
            primary, source = moe_title, "moegirl"
        seen = {normalize(s) for s in (*manual, *blocked, primary, jp)}
        aliases = []
        for cand in candidates:
            norm = normalize(cand)
            if norm in seen or len(norm) < 2 or _NOISE.search(cand) or not re.search(r"[\u4e00-\u9fff]", cand):
                continue
            seen.add(norm)
            if await self.client.fetch_tag_use_count(cand) < 50:
                continue
            if any(_similar(_plain(s), primary) for s in await self.client.fetch_suggest(cand)):
                aliases.append(cand)
        profile = AliasProfile(target.ip_id, target.anime_id, jp, primary, source,
                               tuple(aliases), manual, blocked, sid, timeutil.iso())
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
