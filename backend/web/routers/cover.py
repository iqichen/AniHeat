from fastapi import APIRouter, Path, Request, Response

from ..cover_store import get_asset
from ..shared import database, fail, repo

router = APIRouter()


@router.get("/api/cover/{anime_id}")
def cover(request: Request, anime_id: int = Path(gt=0, lt=2**63), preview: bool = False):
    return _response(request, get_asset(anime_id, preview=preview), preview)


@router.get("/api/cover/character/{char_id}")
def portrait(request: Request, char_id: int = Path(gt=0, lt=2**63), preview: bool = False):
    with database(repo.db_path) as con:
        if not con.execute("SELECT 1 FROM character WHERE char_id=? AND status='active'", (char_id,)).fetchone():
            return _response(request, None, preview)
    return _response(request, get_asset(char_id, character=True, preview=preview), preview)


def _response(request, asset, preview):
    if not asset:
        fail(404, "cover_missing", "暂无封面", headers={"Cache-Control": "no-store"})
    mime, data, digest = asset
    etag = f'"{digest}"'
    headers = {"ETag": etag, "Cache-Control": "public, max-age=0, must-revalidate", "X-Content-Type-Options": "nosniff"}
    if preview:
        headers["Cache-Control"] = "public, max-age=3600, stale-while-revalidate=86400"
    if any(tag.strip().removeprefix("W/") in ("*", etag)
           for tag in request.headers.get("if-none-match", "").split(",")):
        return Response(status_code=304, headers=headers)
    return Response(data, media_type=mime, headers=headers)
