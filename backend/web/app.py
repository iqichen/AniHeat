from __future__ import annotations

import asyncio
import logging
from contextlib import asynccontextmanager

from fastapi import FastAPI, Request
from fastapi.exceptions import RequestValidationError
from fastapi.responses import FileResponse
from starlette.exceptions import HTTPException

from kizashi.inference.service import service as curve_service
from backend.heat import HeatScheduler, HeatStore, init_v2_schema
from backend.version import APP_VERSION

from .cover_store import initialize as initialize_covers
from .index import rebuild
from .routers import admin, anime, aura, cover, curve, heat, meta
from .shared import ApiResponse, ROOT, repo


def create_app(*, enable_background: bool = True):
    @asynccontextmanager
    async def lifespan(app):
        init_v2_schema(repo.db_path)
        initialize_covers()
        scheduler = task = None
        try:
            if enable_background:
                store = HeatStore(db_path=repo.db_path)
                scheduler = HeatScheduler(store=store)
                await scheduler.start()
                app.state.heat_scheduler = app.state.jobs = scheduler
                curve_service.start()
                task = asyncio.create_task(asyncio.to_thread(rebuild, startup=True))
            yield
        finally:
            app.state.heat_scheduler = app.state.jobs = None
            if scheduler:
                await scheduler.stop()
            if task:
                await task

    app = FastAPI(title="AniHeat", version=APP_VERSION, lifespan=lifespan, default_response_class=ApiResponse,
                  docs_url=None, redoc_url=None, openapi_url=None)
    app.state.heat_scheduler = app.state.jobs = None

    @app.exception_handler(RequestValidationError)
    async def invalid(request, exc):
        return ApiResponse(dict(code="invalid_request", message="请求参数无效"), status_code=422)

    @app.exception_handler(HTTPException)
    async def http_error(request: Request, exc):
        if isinstance(exc.detail, dict):
            data = exc.detail
        elif exc.status_code == 404:
            path = request.url.path.lstrip("/")
            if request.method in ("GET", "HEAD") and path.split("/", 1)[0] != "api":
                root = (ROOT / "frontend/dist").resolve()
                asset = (root / path).resolve()
                if asset.is_relative_to(root) and asset.is_file():
                    policy = "public, max-age=31536000, immutable" if path.startswith("assets/") else "no-cache"
                    return FileResponse(asset, headers={"Cache-Control": policy})
                index = root / "index.html"
                if index.is_file() and "/" not in path and not asset.suffix:
                    return FileResponse(index, headers={"Cache-Control": "no-cache"})
            data = dict(code="not_found", message="资源不存在")
        else:
            data = dict(code="http_error", message=str(exc.detail))
        return ApiResponse(data, status_code=exc.status_code, headers=exc.headers)

    @app.exception_handler(Exception)
    async def internal(request, exc):
        logging.exception("API 请求失败")
        return ApiResponse(dict(code="internal_error", message="服务器内部错误"), status_code=500)

    for module in (meta, heat, cover, curve, aura, anime, admin):
        app.include_router(module.router)
    return app
