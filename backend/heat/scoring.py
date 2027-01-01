from __future__ import annotations

import re
import unicodedata
from collections import defaultdict
from collections.abc import Collection, Iterable, Sequence
from dataclasses import dataclass, replace
from functools import lru_cache
from math import fsum, isfinite, sqrt
from statistics import median

from backend.heat_index.percentiles import compute_season_percentiles
from backend.version import HEAT_ALGO

from .models import AnimeTarget, ScoredEntry, TopVideoEvidence, VideoRecord

ALGORITHM_VERSION = HEAT_ALGO
HEAT_SCALE = 1000.0
WEEKLY_HALF_DAYS = 7.0
SEASONAL_HALF_DAYS = 90.0
_SHARED_TOP_N = 5
_SHARED_BETA = 0.4
_ANCHOR_TAU = 4.0
_METRICS = ("like", "favorites", "danmaku", "reply")
_MAX_COUNT = 2**63 - 1
_MOVIE = ("剧场版", "劇場版", "电影", "映画", "大电影", "Movie", "总集篇")
_FILM_RE = re.compile(r"新?[剧劇][场場]版|大?电影|映画|总集篇|movie", re.I)
# These subtitle fragments also occur as ordinary phrases or in other franchises.
# They need a series reference, even when a cached search returned them alone.
_CONTEXTUAL_CORES = frozenset({"谢谢你", "追忆篇", "progressive", "雨过天晴", "最后的人类", "我们的未来"})
# These short titles also occur in videos about unrelated franchises.
_OTHER_FRANCHISES = {
    "巴比伦": ("巴比伦尼亚", "绝对魔兽战线", "fgo"),
    "伊甸": ("战双", "伊甸星原", "崩坏3", "假面骑士"),
    "复仇者": ("东京复仇者", "东京卍复仇者", "复仇者联盟", "漫威", "危机合约", "明日方舟", "海绵宝宝"),
    "魂环": ("斗罗大陆", "唐三", "魂师对决"),
}
# Bilibili spelling variants, restricted to contextual film matches. Never
# queried as standalone IP aliases or written to the shared catalog.
_FILM_SPELLINGS = {
    "物怪": "怪化猫",
    "五等分的花嫁": "五等分的新娘",
    "光之美少女allstars": "光之美少女全明星",
    "数码宝贝大冒险tri": "数码宝贝tri",
    "ssss古立特": "SSSS.GRIDMAN",
}
# These spellings qualify a film marker, never a standalone search or match.
_LOCALIZED_FILM_NAMES = {"游戏人生": "nogamenolife", "ssss古立特": "ssss电光超人", "阿松": "おそ松さん"}
_CHARACTER_TITLES = {("龙珠超", "布罗利")}
_CHAPTER = re.compile(r"第([一二三四五六七八九十]|\d+)章")
_FILM_PART = re.compile(r"第([一二三四五六七八九十]|\d+)(幕|部(?![分队隊]))")
_CINEMA = re.compile(r"首映|观影|影院|上映|票房|预售|观后感|IMAX|刚看完", re.I)
_CHAPTER_NUMBER = {word: str(i) for i, word in enumerate("一二三四五六七八九十", 1)}
_STRUCTURE = re.compile(
    r"第[一二三四五六七八九十百零〇\d]+(?:部分|[季期部幕弹弾章篇话回])|"
    r"(?:part|s(?:eason)?)\d+|\d+(?:st|nd|rd|th)season|(?:前|中|后|後|完结|完結|最终|最終)篇", re.I)
_SUFFIX = re.compile(
    r"\s*(?:第\s*[一二三四五六七八九十\d]+\s*(?:[季期部幕弹弾]|部分)|S(?:eason)?\s*\d+|\d+(?:st|nd|rd|th) Season|Part\.?\s*\d+)\s*$",
    re.I,
)


@lru_cache(maxsize=32768)
def normalize(text: str) -> str:
    return re.sub(r"[\W_]+", "", unicodedata.normalize("NFKC", text or "").casefold())


def parse_duration_minutes(duration_str: str) -> float:
    seconds = 0
    try:
        for part in str(duration_str).split(":"):
            seconds = seconds * 60 + int(part)
        return max(0, seconds) / 60
    except (ValueError, OverflowError):
        return 1.0


@lru_cache(maxsize=4096)
def valid_duration(duration: str) -> bool:
    return 0.25 <= parse_duration_minutes(duration) <= 120.0


def valid_video(video: VideoRecord, *, eval_ts: int | float | None = None) -> bool:
    """离线缓存和搜索结果共用计分入口。无效样本不能挤掉同 BV 的正常记录。"""
    return (
        isinstance(video, VideoRecord) and isinstance(video.bvid, str)
        and bool(video.bvid) and video.bvid == video.bvid.strip()
        and type(video.play) is int and 0 < video.play <= _MAX_COUNT
        and type(video.pubdate) is int and 0 < video.pubdate <= _MAX_COUNT
        and (eval_ts is None or video.pubdate <= eval_ts)
        and type(video.mid) is int and 0 <= video.mid <= _MAX_COUNT
        and type(video.like) is int and 0 <= video.like <= _MAX_COUNT
        and type(video.favorites) is int and 0 <= video.favorites <= _MAX_COUNT
        and type(video.danmaku) is int and 0 <= video.danmaku <= _MAX_COUNT
        and type(video.reply) is int and 0 <= video.reply <= _MAX_COUNT
        and isinstance(video.title, str) and isinstance(video.author, str)
        and isinstance(video.tags, (tuple, list)) and all(isinstance(t, str) for t in video.tags)
        and isinstance(video.duration, str) and valid_duration(video.duration)
    )


def _snapshot_key(v: VideoRecord):
    # 缺采集时间。先保留可识别 UP，再看累计量，冲突时保守取较早投稿时间。
    return (bool(v.mid), v.play, v.like + v.favorites + v.danmaku + v.reply, -v.pubdate,
            v.mid, v.like, v.favorites, v.danmaku, v.reply, v.title, v.author,
            tuple(v.tags), v.duration, isinstance(v.tags, tuple))


def prefer_video(current: VideoRecord | None, candidate: VideoRecord) -> VideoRecord:
    """在已通过同一窗口和匹配条件的同 BV 快照中选一条完整记录，不拼接字段。"""
    if current is None or candidate is current:
        return candidate
    if current.bvid != candidate.bvid:
        raise ValueError("只能比较同 BV 快照")
    return candidate if _snapshot_key(candidate) > _snapshot_key(current) else current


def unique_videos(videos: Iterable[VideoRecord], *, eval_ts: int | float | None = None,
                  target: AnimeTarget | None = None) -> dict[str, VideoRecord]:
    """每个匹配池先过滤再选快照，保留 BV 首次出现顺序，便于增量建索引。"""
    selected = {}
    screen = target and target.is_franchise_movie
    for video in videos:
        if not valid_video(video, eval_ts=eval_ts):
            continue
        if target and target.side_signals and not compute_video_relevance(video, target):
            continue
        if screen:
            if _needs_context(movie_core(target.title, target.ip_name)):
                # Old pools may have been populated by a bare substring such as "的".
                if not compute_video_relevance(video, target):
                    continue
            elif (target.sibling_movie_subtitles or target.sibling_movie_titles) and _sibling_only(
                    target, (normalize(video.title), *map(normalize, video.tags))):
                continue
        selected[video.bvid] = prefer_video(selected.get(video.bvid), video)
    return selected


def _unique(words: Sequence[str]) -> tuple[str, ...]:
    seen = {}
    for word in words:
        if key := normalize(word):
            seen.setdefault(key, word.strip())
    return tuple(seen.values())


@lru_cache(maxsize=8192)
def movie_core(text: str, ip_name: str = "") -> str:
    key = normalize(text)
    if ip_name:
        key = key.replace(normalize(ip_name), "")
    return _STRUCTURE.sub("", _FILM_RE.sub("", key)).strip("0123456789")


def extract_movie_signals(title: str, ip_name: str) -> tuple[str, ...]:
    core = movie_core(title, ip_name)
    return (*_MOVIE, core) if core else _MOVIE


def has_distinct_subtitle(target: AnimeTarget) -> bool:
    # movie_core removes edition numbers for search. Here 0 is the movie's
    # actual title, so apply the normal film discount without querying "0".
    return bool(movie_core(target.title, target.ip_name)) or normalize(target.title) == "剧场版咒术回战0"


def _needs_context(core: str) -> bool:
    return bool(core) and (len(core) <= 2 or core in _CONTEXTUAL_CORES)


def valid_movie_primary(term: str) -> bool:
    return len(normalize(term)) >= 3 and not _SUFFIX.fullmatch(term.strip()) and bool(movie_core(term))


def derive_search_terms(title: str, ip_name: str, auto_aliases: Sequence[str],
                        manual_aliases: Sequence[str], is_franchise_movie: bool, *,
                        movie_primary: str = "") -> tuple[str, ...]:
    if is_franchise_movie:
        core = movie_core(title, ip_name)
        cores = [core] if core else []
        if core and core not in normalize(title):
            # Removing an IP in the middle can concatenate unrelated words,
            # e.g. ANEMONE/交响诗篇 Hi-Evolution -> anemonehievolution.
            cores = [title]
        if _needs_context(core):
            # Retain the full title and qualify weak auto-generated subtitles.
            variant = _FILM_SPELLINGS.get(normalize(ip_name))
            cores = [title]
            if variant and core not in ("的", "剧场", "劇場"):
                cores.append(f"{variant} {core}")
        extra = [s for s in auto_aliases if valid_movie_primary(s)]
        terms = [*cores, *manual_aliases]
        if valid_movie_primary(movie_primary):
            terms.append(movie_primary)
        terms.extend([f"{ip_name} 剧场版" if ip_name else title, *extra])
        return _unique([s for s in terms if movie_core(s) and normalize(s) != normalize(ip_name)
                        and not (_needs_context(core) and normalize(s) == core)])[:4]
    left = re.split(r"[～~：:]|\s+[-—]\s+", title, 1)[0]
    core = _SUFFIX.sub("", left if len(normalize(left)) >= 3 else title).strip()
    if len(normalize(core)) < 3:
        core = title
    return _unique([core or title or ip_name, *manual_aliases, *auto_aliases])[:4]


def video_tags(video: dict) -> Sequence[str]:
    tags = (video.get("parsed_tags") or video.get("tags") or video.get("tag")
            or video.get("parsed_tags_lower") or video.get("parsed_tags_set") or ())
    if isinstance(tags, str):
        return re.split("[,，]", tags)
    if isinstance(tags, (list, tuple, set, frozenset)):
        return tuple(t for t in tags if isinstance(t, str))
    return ()


def _contains(fields, key):
    return bool(key) and any(key in field for field in fields)


def _film_context(target: AnimeTarget, fields: Sequence[str]) -> bool:
    return any(key not in target.blocked_terms and _contains(fields, key)
               for key in map(normalize, (target.ip_name, *target.ip_aliases)))


def _film_variant(target: AnimeTarget, fields: Sequence[str]) -> bool:
    ip = normalize(target.ip_name)
    variant = normalize(_FILM_SPELLINGS.get(ip, ""))
    if not variant or variant in target.blocked_terms:
        return False
    if _contains(fields, variant):
        return True
    # The series and its edition are often split over a title and several tags.
    # A single F (e.g. F35) is never enough to establish either one.
    if (ip == "光之美少女allstars" and movie_core(target.title, target.ip_name) == "f"
            and _contains(fields, "光之美少女")):
        return (_contains(fields, "光之美少女f") or _contains(fields, "全明星")
                or _contains(fields, "allstars") or _contains(fields, "20周年"))
    return False


def _subtitle_hit(target: AnimeTarget, fields: Sequence[str], core: str, title: str = "") -> bool:
    if not _contains(fields, core) or core in ("的", "剧场", "劇場"):
        return False
    if not _needs_context(core) and core not in target.blocked_terms:
        return True
    if len(core) == 1:
        # Do not combine independent tags like 游戏人生 + 从零开始的异世界生活,
        # or take the F from "All Stars feat.".
        names = (target.ip_name, *target.ip_aliases, _FILM_SPELLINGS.get(normalize(target.ip_name), ""))
        names = [key for name in names if (key := normalize(name)) and key not in target.blocked_terms]
        if normalize(target.ip_name) == "光之美少女allstars" and _contains(fields, "光之美少女"):
            names.extend(("全明星", "allstars", "光之美少女"))
        raw = unicodedata.normalize("NFKC", title).casefold()
        token = (bool(re.search(r"(?<![a-z0-9])" + re.escape(core) + r"(?![a-z0-9])", raw))
                 if core.isascii() else core in re.split(r"[\W_]+", raw))
        if not (core in fields or token
                or any(name + core in field and (not core.isascii() or
                       re.search(re.escape(name + core) + r"(?![a-z0-9])", field))
                       for name in names for field in fields)):
            return False
    # A denied standalone keyword can still occur in the complete film title.
    return _film_context(target, fields) or _film_variant(target, fields)


def _sibling_only(target: AnimeTarget, fields: Sequence[str]) -> bool:
    own = movie_core(target.title, target.ip_name)
    # Numbered films share a title even when a post uses only an abbreviated
    # series name. An explicit roundup of both parts still belongs to both.
    part = _FILM_PART.search(normalize(target.title))
    if part:
        number, unit = part.groups()
        mentioned = {_CHAPTER_NUMBER.get(n, n) for field in fields
                     for n, u in _FILM_PART.findall(field) if u == unit}
        if mentioned and any((other := _FILM_PART.search(name)) and other[2] == unit
                             for name in target.sibling_movie_titles):
            return _CHAPTER_NUMBER.get(number, number) not in mentioned
    chapters = _chapters(normalize(target.title))
    if chapters:
        mentioned = _chapters(" ".join(fields))
        if mentioned and not chapters.intersection(mentioned):
            # A separate, unique subtitle can still identify a second film.
            if not (_subtitle_hit(target, fields, own) and not _shared_chapter_core(target, own)):
                return True
    # Remove only fully named siblings. Separate evidence for both films in
    # a roundup must survive, including a standalone tag for the target.
    rest = fields
    for name in target.sibling_movie_titles:
        if _contains(rest, name):
            rest = tuple(f.replace(name, " ") for f in rest)
    title = normalize(target.title)
    if ((title != normalize(target.ip_name) and _contains(rest, title))
            or _subtitle_hit(target, rest, own)):
        return False
    if rest is not fields:
        return True
    # Single-character fragments such as "的" or "f" cannot identify a sibling.
    chapter_fields = tuple(field.replace("決", "决").replace("喪", "丧") for field in fields)
    if own.startswith("dieneuethese"):
        chapter_fields = tuple(re.sub(r"(?:dieneuethese|银河英雄传说)第4[期季]策谋", "dieneuethese策谋",
                                      field.replace("謀", "谋")) for field in chapter_fields)
    # Chinese captions for the Code Geass films often omit the Roman numeral.
    if own in {"i兴道", "ii叛道", "iii皇道"}:
        editions = {name for name in ("兴道", "叛道", "皇道") if _contains(fields, name)}
        if editions:
            return own[-2:] not in editions
    return any(len(key) >= 2 and key not in ("剧场", "劇場") and _contains(chapter_fields, key) and
               (not _needs_context(key) or _film_context(target, fields) or _film_variant(target, fields))
               for key in target.sibling_movie_subtitles)


def compute_video_relevance(video: VideoRecord, target: AnimeTarget, long_keys=()) -> bool:
    tags = [normalize(t) for t in video.tags]
    title = normalize(video.title)
    other = _OTHER_FRANCHISES.get(target.title)
    if other and any(_contains((title, *tags), name) for name in other):
        return False
    # “也不例外” and similar prose are not a reference to Netflix's Exception.
    if target.title == "例外" and "例外" not in tags and "《例外》" not in video.title:
        if not any(_contains((title, *tags), k) for k in ("网飞", "netflix", "exception", "天野喜孝")):
            return False

    def tagged(terms):
        return any(key in tag for term in terms if (key := normalize(term)) for tag in tags)

    terms = target.search_terms
    if target.side_signals:
        # Require both series context and an edition cue, including in old pools.
        fields = (title, *tags)
        return (any(_contains(fields, key) for key in target.side_signals)
                and any(_contains(fields, normalize(t)) for t in terms if normalize(t)))
    if target.is_franchise_movie:
        if (normalize(target.title) == "名侦探柯南vs怪盗基德" and "柯南vs基德" in title
                and any(key in title for key in ("m27", "总集篇", "先导集"))):
            return True
        if (target.sibling_movie_subtitles or target.sibling_movie_titles) and _sibling_only(target, (title, *tags)):
            return False
        core = movie_core(target.title, target.ip_name)
        if (chapters := _chapters(normalize(target.title))) and chapters.intersection(_chapters(" ".join((title, *tags)))):
            if _film_variant(target, (title, *tags)):
                return True
        if _needs_context(core):
            fields = (title, *tags)
            if _subtitle_hit(target, fields, core, video.title) or (
                    _film_variant(target, fields) and any(_FILM_RE.search(f) for f in fields)):
                return True
            # Short IPs in "物怪庵" or "赛亚人" are not evidence of a film about
            # "物怪" or "亚人". Keep full title, independent tags and word tokens.
            ip = normalize(target.ip_name)
            if len(ip) <= 2 and ip not in tags:
                if ip and ip not in target.blocked_terms and any(
                        normalize(marker) + ip in title or ip + normalize(marker) in title for marker in _MOVIE):
                    return True
                if ip not in {normalize(s) for s in re.split(r"[\W_]+", video.title)}:
                    terms = tuple(s for s in terms if normalize(s) != ip)
            terms = tuple(s for s in terms if normalize(s) != core)
        terms = tuple(s for s in terms if movie_core(s))
    tag_hit = tagged(terms)
    title_hit = any(k in title for t in terms if (k := normalize(t)))
    return title_hit or (tag_hit and not any(key in title for key in long_keys))


def compute_dynamic_baseline(all_videos: Sequence[VideoRecord], *, eval_ts: int | float | None = None) -> dict:
    if eval_ts is not None:
        _check_cutoff(eval_ts)
    return _baseline(unique_videos(all_videos, eval_ts=eval_ts).values())


def _baseline(valid: Collection[VideoRecord]) -> dict:
    plays = sorted(v.play for v in valid)
    if not plays:
        return {"p0": 0.0, "rates": dict.fromkeys(_METRICS, 0.0)}
    i, remainder = divmod(len(plays) - 1, 4)
    p0 = float(plays[i])
    if remainder:
        p0 += (plays[i + 1] - plays[i]) * remainder / 4
    total = sum(plays)
    rates = {}
    for key in _METRICS:
        counts = [getattr(v, key) for v in valid]
        rates[key] = median(x / v.play for x, v in zip(counts, valid)) or sum(counts) / total
    return {"p0": p0, "rates": rates}


Contribution = tuple[VideoRecord, float]


@dataclass(frozen=True, slots=True)
class RawScore:
    total: float
    video_count: int
    up_count: int
    items: list[Contribution]


def _contribution_order(item: Contribution) -> tuple[float, str]:
    video, value = item
    return -value, video.bvid


def _check_cutoff(eval_ts):
    if type(eval_ts) not in (int, float) or not 0 <= eval_ts <= _MAX_COUNT:
        raise ValueError("eval_ts 必须为有效时间戳")


def _check_window(half_days, eval_ts):
    if type(half_days) not in (int, float) or not 0 < half_days <= _MAX_COUNT:
        raise ValueError("half_days 必须为正数")
    _check_cutoff(eval_ts)


def _parameters(baseline: dict):
    if not isinstance(baseline, dict) or not isinstance(baseline.get("rates", {}), dict):
        raise ValueError("基线格式无效")
    p0 = baseline.get("p0")
    rates = baseline.get("rates", baseline)
    metrics = [(key, rates.get(key, 0.0)) for key in _METRICS]
    # 每个计数为有符号 64 位非负整数，播放量至少 1；转浮点时上限可能向上舍入。
    if any(type(x) not in (int, float) or not 0 <= x <= float(_MAX_COUNT)
           for x in (p0, *(rate for _, rate in metrics))):
        raise ValueError("基线播放量和互动率超出有效范围")
    return p0, [(key, r, r * p0) for key, r in metrics]


def raw_contributions(videos: Sequence[VideoRecord], baseline: dict, *, half_days: float,
                      eval_ts: int) -> RawScore:
    """单实体 L2 热度、视频数、UP 数与反投影证据。"""
    _check_window(half_days, eval_ts)
    return _score(unique_videos(videos, eval_ts=eval_ts).values(), _parameters(baseline), half_days, eval_ts)


def work_weight(v: VideoRecord, t: AnimeTarget) -> float:
    """Discount a loose series tag or an embedded short name, once per work."""
    if t.cast_names is None:
        return 1.0
    title = normalize(v.title)
    ip = normalize(t.ip_name)
    short = len(ip) <= 2
    for term in t.search_terms:
        key = normalize(term)
        if key and (key != ip or not short) and key in title:
            return 1.0
    if any(name in title for name in t.cast_names if name != ip):
        return 1.0
    # Clips often use the exact show tag and a joke as the entire title.
    tags = tuple(map(normalize, v.tags))
    if any(len(key := normalize(term)) >= 3 and key in tags for term in t.search_terms):
        return 1.0
    if short:
        # 《死神》 is explicit. A loose substring like 小死神 needs another cue.
        if ip and ip in map(normalize, re.split(r"[\W_]+", v.title)):
            return 1.0
        if any(name != ip and _contains(tags, name) for name in t.cast_names):
            return 1.0
    return 1 / 3


def _score(videos: Collection[VideoRecord], parameters, half_days: float, eval_ts: int,
           weights: dict[str, float] | None = None) -> RawScore:
    p0, metrics = parameters
    squares = defaultdict(list)
    items = []
    for v in videos:
        plays = v.play + p0
        quality = fsum(
            sqrt((1 + (getattr(v, key) + prior) / (r * plays)) / 2) if r else 1.0
            for key, r, prior in metrics
        ) / len(metrics)
        age_ratio = (eval_ts - v.pubdate) / 86400 / half_days
        score = sqrt(v.play) * quality / (1 + age_ratio * age_ratio) * HEAT_SCALE
        if weights is not None:
            score *= weights[v.bvid]
        squared = score * score
        if not isfinite(squared) or squared <= 0:
            raise ValueError("基线或时间参数导致热度数值溢出或下溢")
        group = v.mid or v.bvid  # 有效 MID 为正整数，与字符串 BV 键不会发生冲突。
        squares[group].append(squared)
        items.append((v, group, squared))
    # 分组与组间都稳定求和，异步搜索的返回顺序不影响同分名次。
    try:
        ups = {group: sqrt(fsum(values)) for group, values in squares.items()}
    except OverflowError as exc:
        raise ValueError("基线导致 UP 热度数值溢出") from exc
    total = fsum(ups.values())
    # 仅有一稿时直取组分，避免反投影舍入成 100.00000000000002%。
    contributions = [(v, ups[group] if len(squares[group]) == 1 else x / ups[group])
                     for v, group, x in items]
    contributions.sort(key=_contribution_order)
    return RawScore(total, len(items), len(ups), contributions)


def _evidence(items: Sequence[Contribution], total: float, limit: int) -> tuple[TopVideoEvidence, ...]:
    """占比的分母为全量得分，截断展示不重新归一化。"""
    if total <= 0 or limit <= 0:
        return ()
    return tuple(TopVideoEvidence(v.bvid, v.title, v.author, v.mid, v.play, v.pubdate, c, c / total)
                 for v, c in items[:limit])


def score_videos(videos: Sequence[VideoRecord], baseline: dict, *, half_days: float, eval_ts: int,
                 top_k_videos: int = 3):
    raw = raw_contributions(videos, baseline, half_days=half_days, eval_ts=eval_ts)
    return raw.total, raw.video_count, raw.up_count, _evidence(raw.items, raw.total, top_k_videos)


def _chapters(text: str) -> set[str]:
    numbers = {_CHAPTER_NUMBER.get(word, word) for word in _CHAPTER.findall(text)}
    numbers.update(a or b for a, b in re.findall(r"crownhandler(?:chapter(\d+)|(\d+)章)", text))
    return numbers


def _shared_chapter_core(target: AnimeTarget, core: str) -> bool:
    return any(movie_core(s, target.ip_name) == core for s in target.sibling_movie_titles)


def _film_marker_hit(target: AnimeTarget, fields: Sequence[str]) -> bool:
    """Avoid attributing another movie's announcement to every IP in the tags."""
    # 系列标签常指其他电影。专属副标题和审核过的片名仍可确认本片。
    if normalize(target.ip_name) == "蜡笔小新" and movie_core(target.title, target.ip_name) == "梦境世界大突击":
        return False
    marked = [field for field in fields if _FILM_RE.search(field)]
    if not marked or not (_film_context(target, fields) or _film_variant(target, fields)):
        return False
    if any(_film_context(target, (f,)) or _film_variant(target, (f,)) for f in marked):
        return True
    if (any(_FILM_RE.fullmatch(f) for f in marked)
            and (_film_context(target, fields[:1]) or _film_variant(target, fields[:1]))):
        return True
    # Some uploads use a localized title with a Chinese series tag. A generic
    # trailer caption or an explicit edition can also span multiple fields.
    names = (_LOCALIZED_FILM_NAMES.get(normalize(target.ip_name), ""), normalize(target.name_jp))
    return (any(name not in target.blocked_terms and _contains(marked, name) for name in names)
            or bool(re.fullmatch(r"(?:动画|剧场)?(?:剧场版|电影|总集篇)(?:预告片?|pv)?", fields[0]))
            or (normalize(target.ip_name) == "光之美少女allstars" and _contains(fields, "20周年")))


def _exact_movie_match(video: VideoRecord, target: AnimeTarget) -> bool:
    fields = (normalize(video.title), *map(normalize, video.tags))
    core = movie_core(target.title, target.ip_name)
    if normalize(target.title) == "剧场版咒术回战0":
        return _film_marker_hit(target, fields) or any(
            re.search(r"(?:咒术回战|咒術迴戰|呪術廻戦|咒回|jujutsukaisen)(?:0|零)(?!\d|卷|秒|集|话)", f)
            for f in fields)
    if core == "五等分的新娘" and normalize(target.ip_name) == "五等分的花嫁":
        # 新娘 and 花嫁 are two translations of the same series name.
        return _film_marker_hit(target, fields) or bool(
            "五等分" in fields[0] and _FILM_RE.search(fields[0]) and _film_context(target, fields))
    if core == "大雄的绘画奇遇记" and normalize(target.ip_name) == "哆啦a梦":
        # Retrospectives of older movies also carry 哆啦A梦剧场版 tags.
        return "哆啦a梦新剧场版" in fields[0] or any(_contains(fields, word) for word in (
            "绘画奇遇记", "绘画世界奇遇记", "大雄之绘画奇遇", "绘世界物语", "绘画世界物语",
            "繪畫奇遇記", "繪畫世界物語", "絵世界物語", "nobitanoesekaimonogatari"))
    # “安室透 VS 怪盗基德”等混剪也含有同一副标题，需核对对战双方。
    if core == "vs怪盗基德" and normalize(target.ip_name) == "名侦探柯南":
        return any(_contains(fields, key) for key in ("柯南vs怪盗基德", "柯南vs基德", "conanvskaitoukid"))
    subtitle = _subtitle_hit(target, fields, core, video.title)
    chapters = _chapters(normalize(target.title))
    if chapters and (not subtitle or _shared_chapter_core(target, core)):
        mentioned = _chapters(" ".join(fields))
        if mentioned:
            return bool(chapters & mentioned) and (
                subtitle or _film_context(target, fields) or _film_variant(target, fields))
        # Only the first, still unambiguous chapter can omit its number.
        # Require film context in the caption itself, never just a tag cloud.
        if chapters != {"1"} or any(_chapters(s) for s in target.sibling_movie_titles):
            return False
        caption = fields[0]
        if not (_FILM_RE.search(caption) or _CINEMA.search(caption)) or not _film_context(target, fields):
            return False
        parts = _CHAPTER.split(normalize(target.title))
        return _film_context(target, (caption,)) or any(
            len(key := movie_core(part, target.ip_name).removesuffix("篇")) >= 3 and key in caption
            for part in parts[::2])
    if subtitle and (normalize(target.ip_name), core) in _CHARACTER_TITLES:
        # The name can describe the character in unrelated editions. Retain
        # broad IP credit, but require the film title or a movie marker to anchor.
        return _contains(fields, normalize(target.title)) or _film_marker_hit(target, fields)
    if subtitle and core not in fields[0] and any(
            len(s) >= 2 and _contains(fields[1:], s) for s in target.sibling_movie_subtitles):
        # A tag cloud listing multiple films is not a dedicated title. A
        # roundup explicitly naming both films in the caption remains valid.
        return False
    if subtitle or _film_marker_hit(target, fields):
        return True
    # Explicit film aliases (including reviewed short ones) still count.
    excluded = {core, *(normalize(s) for s in (target.ip_name, *target.ip_aliases)), *target.blocked_terms}
    if len(core) == 1 and core.isascii():
        excluded.update(normalize(s) for s in target.search_terms if normalize(s).endswith(core))
    return any(key not in excluded and movie_core(key, target.ip_name) and _contains(fields, key)
               for key in map(normalize, target.search_terms))


def _soft_anchor(items: list[Contribution], anchors: set[str]) -> tuple[float, list[Contribution]]:
    """只折减泛电影投稿。同一 BV 获得过明确归属时保留全额。"""
    exact, broad = [], []
    for item in items:
        (exact if item[0].bvid in anchors else broad).append(item)
    exact_heat = fsum(c for _, c in exact)
    broad_heat = fsum(c for _, c in broad)
    if not exact_heat:
        return 0.0, []
    # A1: p = 0.5
    discount = sqrt(exact_heat / (exact_heat + _ANCHOR_TAU * broad_heat))
    exact.extend((v, c * discount) for v, c in broad)
    exact.sort(key=_contribution_order)
    return exact_heat + broad_heat * discount, exact


class SharedTopFive:
    """冻结原始 Top 5。番剧按 IP 去重，角色在每部番内按角色 ID 去重。"""

    def __init__(self, candidates: Iterable[tuple[str | int, RawScore]]) -> None:
        roots: dict[str, dict[str | int, float]] = defaultdict(dict)
        for entity_id, raw in candidates:
            if not isfinite(raw.total) or raw.total <= 0:
                continue
            root = sqrt(raw.total)  # gamma = 0.5
            for video, _ in raw.items[:_SHARED_TOP_N]:
                group = roots[video.bvid]
                group[entity_id] = max(group.get(entity_id, 0.0), root)
        self._scales = {bvid: len(group) ** _SHARED_BETA / fsum(group.values())
                        for bvid, group in roots.items() if len(group) > 1}

    def finalize(
        self, raw: RawScore, limit: int, *, exact: set[str] | None = None,
    ) -> tuple[float, tuple[TopVideoEvidence, ...]]:
        if not isfinite(raw.total) or raw.total <= 0:
            return 0.0, ()
        total, items = raw.total, raw.items
        head = items[:_SHARED_TOP_N]
        if any(v.bvid in self._scales for v, _ in head):
            root = sqrt(total)
            items = items.copy()
            for index, (video, value) in enumerate(head):
                scale = self._scales.get(video.bvid)
                if scale is not None:
                    items[index] = video, value * min(1.0, scale * root)
            total = fsum(c for _, c in items)
            items.sort(key=_contribution_order)
        if exact is not None:
            total, items = _soft_anchor(items, exact)
        return total, _evidence(items, total, limit)


@dataclass(slots=True)
class _Edition:
    target: AnimeTarget
    videos: dict[str, VideoRecord]
    exact: set[str] | None  # None for works that do not need a movie-specific anchor.

    @property
    def eligible(self) -> bool:
        return bool(self.videos) and (self.exact is None or bool(self.exact))


def _series_score(editions: list[_Edition], params, half_days, eval_ts):
    """选出代表作，合并各版合格投稿，再按整部系列计算同 UP 贡献。"""
    active = [e for e in editions if e.eligible]
    if not active:
        # Keep observed counts for diagnostics, without admitting unanchored clips.
        first = min(editions, key=lambda e: e.target.anime_id)
        ups = {v.mid or v.bvid for v in first.videos.values()}
        return first.target, RawScore(0.0, len(first.videos), len(ups), []), None

    merged = {}
    weights = {}
    exact = set()
    best = None
    for e in active:
        t = e.target
        own = {key: work_weight(v, t) for key, v in e.videos.items()}
        raw = _score(e.videos.values(), params, half_days, eval_ts, own)
        if len(active) == 1:
            return t, raw, e.exact
        # Volume after the film discount selects the label only. Cross-IP
        # sharing is applied once, after merging, to the series' actual top five.
        score = raw.total if e.exact is None else _soft_anchor(raw.items, e.exact)[0]
        if best is None or (score, -t.anime_id) > (best[0], -best[1].anime_id):
            best = score, t
        for key, v in e.videos.items():
            previous = merged.get(key)
            if previous != v:
                if prefer_video(previous, v) is previous:
                    continue
                merged[key] = v
                weights[key] = own[key]
                exact.discard(key)
            else:
                weights[key] = max(weights[key], own[key])
            if e.exact is None or key in e.exact:
                exact.add(key)
    combined = _score(merged.values(), params, half_days, eval_ts, weights)
    return best[1], combined, exact if len(exact) < len(merged) else None


def score_season_pool(targets: Sequence[AnimeTarget], videos_by_anime: dict[int, Sequence[VideoRecord]],
                      *, half_days: float, eval_ts: int, baseline: dict | None = None,
                      top_k_videos: int = 3,
                      evidence_by_ip: dict[str, list[VideoRecord]] | None = None) -> tuple[list[ScoredEntry], dict]:
    """Rank one series per slot. Offline audits may retain the exact snapshots used for each IP."""
    _check_window(half_days, eval_ts)
    series = defaultdict(list)
    pool = {}
    for t in targets:
        if t.is_sensitive:
            continue
        videos = unique_videos(videos_by_anime.get(t.anime_id, ()), eval_ts=eval_ts, target=t)
        exact = None
        if t.is_franchise_movie and has_distinct_subtitle(t):
            exact = {key for key, v in videos.items() if _exact_movie_match(v, t)}
        edition = _Edition(t, videos, exact)
        series[t.ip_id].append(edition)
        if baseline is None and edition.eligible:
            for key, video in videos.items():
                pool[key] = prefer_video(pool.get(key), video)
    if baseline is None:
        baseline = _baseline(pool.values())
    params = _parameters(baseline)
    candidates = [_series_score(group, params, half_days, eval_ts) for group in series.values()]
    budget = SharedTopFive((t.ip_id, raw) for t, raw, _ in candidates)
    entries = []
    for t, raw, exact in candidates:
        if evidence_by_ip is not None:
            evidence_by_ip[t.ip_id] = [v for v, _ in raw.items]
        score, top = budget.finalize(raw, top_k_videos, exact=exact)
        entries.append(ScoredEntry(t.anime_id, t.bgm_id, t.ip_id, t.title, score, 0, 0.0,
                                   raw.video_count, raw.up_count, top_videos=top))
    entries.sort(key=lambda e: (-e.score, e.anime_id))
    percentiles = compute_season_percentiles([e.score for e in entries])
    ranked = [replace(e, rank=i, season_pct=p) for i, (e, p) in
              enumerate(zip(entries, percentiles), 1)]
    for t in sorted((t for t in targets if t.is_sensitive), key=lambda t: t.anime_id):
        ranked.append(ScoredEntry(t.anime_id, t.bgm_id, t.ip_id, t.title, 0.0, len(ranked) + 1,
                                  0.0, 0, 0, flags=("SENSITIVE",)))
    return ranked, baseline
