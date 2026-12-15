from __future__ import annotations

import json
from functools import lru_cache
from pathlib import Path
from urllib.parse import quote

from fastapi import APIRouter, Request, Response
from fastapi.responses import StreamingResponse

from backend.server import music

from ..shared import ROOT, fail, label

router = APIRouter()
QUOTES = ROOT / "data/quotes.json"


@lru_cache(maxsize=1)
def _read_quotes(mtime):
    return json.loads(QUOTES.read_text(encoding="utf-8-sig"))


@router.get("/api/quotes")
def quotes():
    try:
        return _read_quotes(QUOTES.stat().st_mtime_ns)
    except (OSError, ValueError):
        return []


def poster_response(season, job_id=""):
    from backend.server import boards
    key = label(season)
    png = boards.poster_png(key, job_id)
    if not png:
        boards.board_payload(key, job_id)
        png = boards.poster_png(key, job_id)
    if not png:
        fail(404, "poster_not_found", "该季度暂无海报")
    return Response(png, media_type="image/png")


@router.get("/api/poster")
def poster(season: str):
    return poster_response(season)


@router.get("/api/music")
def playlist():
    return music.playlist()


def chunks(path, start, length):
    with path.open("rb") as stream:
        stream.seek(start)
        while length:
            chunk = stream.read(min(length, 64 * 1024))
            if not chunk:
                break
            yield chunk
            length -= len(chunk)


@router.api_route("/music/{track}", methods=["GET", "HEAD"])
def audio(track: str, request: Request):
    target = music.resolve("/music/" + quote(track)) if ":" not in track else None
    if not target:
        fail(404, "track_not_found", "歌曲不存在")
    path = Path(target[0]).resolve()
    if path.parent != Path(music.music_dir()).resolve():
        fail(404, "track_not_found", "歌曲不存在")
    size = path.stat().st_size
    headers = {"Accept-Ranges": "bytes"}
    start, end = 0, size - 1
    header = request.headers.get("range")
    if header is not None:
        bounds = music.parse_range(header, size) if len(header) < 128 else None
        if not bounds:
            headers["Content-Range"] = f"bytes */{size}"
            fail(416, "invalid_range", "音频范围无效", headers)
        start, end = bounds
        headers["Content-Range"] = f"bytes {start}-{end}/{size}"
    length = end - start + 1
    headers["Content-Length"] = str(length)
    kwargs = dict(status_code=206 if header else 200, headers=headers, media_type=target[1])
    if request.method == "HEAD":
        return Response(**kwargs)
    return StreamingResponse(chunks(path, start, length), **kwargs)
