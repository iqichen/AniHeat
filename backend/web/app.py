from __future__ import annotations

import asyncio
import inspect
import logging
import threading
from contextlib import asynccontextmanager
from functools import lru_cache

from fastapi import FastAPI, Request
from fastapi.exceptions import RequestValidationError
from fastapi.responses import FileResponse
from starlette.exceptions import HTTPException

from kizashi.inference.service import service as curve_service
from backend.heat_index.schema import read_write

from .index import rebuild
from .routers import admin, anime, curve, heat, media, overview
from .shared import ApiResponse, ROOT, repo


@lru_cache(maxsize=1)
def start_workers():
    from backend.lib import bili
    from backend.server import runtime
    from .queue import jobs

    async def probe():
        try:
            result = bili._ensure_probe()
            if inspect.isawaitable(result):
                await result
        except Exception:
            logging.exception("B 站探测启动失败")

    curve_service.start()
    threading.Thread(target=jobs.watch_thread, name="rank-watch", daemon=True).start()
    asyncio.run_coroutine_threadsafe(probe(), runtime.loop)
    return jobs


def create_app(*, enable_background: bool = True):
    @asynccontextmanager
    async def lifespan(app):
        with read_write(repo.index_db):
            pass
        task = None
        if enable_background:
            app.state.jobs = start_workers()
            task = asyncio.create_task(asyncio.to_thread(rebuild, startup=True))
        try:
            yield
        finally:
            if task:
                await task

    app = FastAPI(title="AniHeat", version="2.0.0", lifespan=lifespan, default_response_class=ApiResponse,
                  docs_url=None, redoc_url=None, openapi_url=None)
    app.state.jobs = None

    @app.exception_handler(RequestValidationError)
    async def invalid(request, exc):
        return ApiResponse(dict(code="invalid_request", message="请求参数无效"), status_code=422)

    @app.exception_handler(HTTPException)
    async def http_error(request: Request, exc):
        if isinstance(exc.detail, dict):
            data = exc.detail
        elif exc.status_code == 404:
            path = request.url.path.lstrip("/")
            if request.method in ("GET", "HEAD") and path.split("/")[0] not in ("api", "music"):
                root = (ROOT / "frontend/dist").resolve()
                asset = (root / path).resolve()
                if asset.is_relative_to(root) and asset.is_file():
                    return FileResponse(asset)
                index = root / "index.html"
                if index.is_file() and not asset.suffix:
                    return FileResponse(index)
            data = dict(code="not_found", message="资源不存在")
        else:
            data = dict(code="http_error", message=str(exc.detail))
        return ApiResponse(data, status_code=exc.status_code, headers=exc.headers)

    @app.exception_handler(Exception)
    async def internal(request, exc):
        logging.exception("API 请求失败")
        return ApiResponse(dict(code="internal_error", message="服务器内部错误"), status_code=500)

    for module in (overview, heat, curve, anime, admin, media):
        app.include_router(module.router)
    return app
