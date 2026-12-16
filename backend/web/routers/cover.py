from fastapi import APIRouter, Path, Request, Response
from fastapi.responses import RedirectResponse

from ..cover_store import get_asset
from ..shared import database, fail, repo

router = APIRouter()


@router.get("/api/cover/bgm/{bgm_id}")
def saved_cover(bgm_id: int = Path(gt=0, lt=2**63)):
    """Older local shelves only stored Bangumi IDs. Resolve them without accepting external URLs."""
    with database(repo.db_path) as con:
        row = con.execute("SELECT anime_id FROM anime WHERE bgm_id=?", (bgm_id,)).fetchone()
    if not row:
        fail(404, "cover_missing", "暂无封面")
    return RedirectResponse(f"/api/cover/{row[0]}")


@router.get("/api/cover/{anime_id}")
def cover(request: Request, anime_id: int = Path(gt=0, lt=2**63)):
    return _response(request, get_asset(anime_id))


@router.get("/api/cover/character/{char_id}")
def portrait(request: Request, char_id: int = Path(gt=0, lt=2**63)):
    return _response(request, get_asset(char_id, character=True))


def _response(request, asset):
    if not asset:
        fail(404, "cover_missing", "暂无封面", headers={"Cache-Control": "no-store"})
    mime, data, digest = asset
    etag = f'"{digest}"'
    headers = {"ETag": etag, "Cache-Control": "public, max-age=86400", "X-Content-Type-Options": "nosniff"}
    if any(tag.strip().removeprefix("W/") in ("*", etag)
           for tag in request.headers.get("if-none-match", "").split(",")):
        return Response(status_code=304, headers=headers)
    return Response(data, media_type=mime, headers=headers)
