from __future__ import annotations

import asyncio
from collections import deque
from uuid import uuid4

from backend.lib import timeutil

from .engine import HeatEngine
from .store import HeatStore


class HeatScheduler:
    def __init__(self, store: HeatStore | None = None, engine: HeatEngine | None = None,
                 *, db_path=None, index_db=None):
        self.store = store or getattr(engine, "store", None) or HeatStore(db_path=db_path, index_db=index_db)
        self.engine = engine
        self._owns_engine = engine is None
        self._stopping = False
        self._pending = deque()
        self._history = deque(maxlen=100)
        self._ready = asyncio.Event()
        self._worker = self._task = self._current = None
        self._ip_inflight = {}

    def _engine(self) -> HeatEngine:
        if self.engine is None:
            self.engine = HeatEngine(store=self.store)
        return self.engine

    async def start(self) -> None:
        if self._worker is None:
            self._stopping = False
            self._worker = asyncio.create_task(self._worker_loop())

    async def stop(self) -> None:
        self._stopping = True
        while self._pending:
            job, _ = self._pending.popleft()
            self._finish(job, "cancelled")
        # Cancelling the worker also cancels the child it is awaiting.
        tasks = [t for t in (self._worker, *self._ip_inflight.values()) if t]
        for task in tasks:
            task.cancel()
        await asyncio.gather(*tasks, return_exceptions=True)
        self._worker = None
        self._ip_inflight.clear()
        if self._owns_engine and self.engine is not None:
            await self.engine.client.close()
            self.engine = None

    def _enqueue(self, kind, season, period, **options):
        if self._stopping:
            raise RuntimeError("调度器已停止")
        job = dict(jobId=uuid4().hex, season=season, periodType=period, kind=kind,
                   status="queued", progress=0, stage="queued", message="",
                   createdAt=timeutil.iso(), finishedAt=None)
        self._pending.append((job, options))
        self._ready.set()
        return job.copy()

    def submit_board(self, season: str, *, period_type: str = "seasonal",
                     deep_count: int = 20, publish: bool = True) -> dict:
        if period_type not in ("weekly", "seasonal"):
            raise ValueError("榜单周期无效")
        for job in self._active():
            if (job["kind"] == "board" and job["season"] == season
                    and job["periodType"] == period_type):
                return job.copy()
        return self._enqueue("board", season, period_type, deep_count=deep_count, publish=publish)

    def submit_alias_sync(self, season: str, *, limit: int | None = None, force: bool = False) -> dict:
        return self._enqueue("alias_sync", season, None, limit=limit, force=force)

    def _active(self):
        if self._current:
            yield self._current
        for job, _ in self._pending:
            yield job

    def items(self) -> list[dict]:
        return [job.copy() for job in (*self._active(), *self._history)]

    def status_payload(self, job_id: str | None = None) -> dict:
        current = self._current
        focus = current if job_id is None else next(
            (j for j in self.items() if j["jobId"] == job_id), None)
        return dict(status="running" if current else "idle", running=bool(current),
                    current=current.copy() if current else None,
                    queue=[j.copy() for j, _ in self._pending],
                    progress=focus["progress"] if focus else 0,
                    stage=focus["stage"] if focus else "idle")

    def cancel(self, job_id: str) -> dict:
        if self._current and self._current["jobId"] == job_id:
            return dict(ok=self._task.cancel(), jobId=job_id)
        for entry in self._pending:
            job, _ = entry
            if job["jobId"] == job_id:
                self._pending.remove(entry)
                self._finish(job, "cancelled")
                return dict(ok=True, jobId=job_id)
        return dict(ok=False, jobId=job_id)

    def _finish(self, job, status, message=""):
        job.update(status=status, stage=status, message=message, finishedAt=timeutil.iso())
        if status == "done":
            job["progress"] = 100
        self._history.appendleft(job)

    async def _worker_loop(self):
        while True:
            if not self._pending:
                self._ready.clear()
                await self._ready.wait()
                continue
            job, options = self._pending.popleft()
            self._current = job
            job.update(status="running", stage=job["kind"])
            self._task = asyncio.create_task(self._run(job, options))
            try:
                result, = await asyncio.gather(self._task, return_exceptions=True)
            except asyncio.CancelledError:
                self._finish(job, "cancelled")
                raise
            else:
                if isinstance(result, asyncio.CancelledError):
                    self._finish(job, "cancelled")
                elif isinstance(result, Exception):
                    self._finish(job, "failed", str(result))
                else:
                    self._finish(job, "done")
            finally:
                self._task = self._current = None

    async def _run(self, job, options):
        def progress(stage, done, total):
            pct = 100 * done // max(1, total)
            if stage in ("screen", "deep"):
                pct = (50 if stage == "deep" else 0) + pct // 2
            job.update(stage=stage, progress=pct, message=f"{done}/{total}")

        if job["kind"] == "board":
            await self._engine().run_season(job["season"], period_type=job["periodType"],
                                            progress_cb=progress, **options)
        else:
            from .aliases import AliasResolver

            resolver = AliasResolver(store=self.store, client=self._engine().client)
            failures = []
            targets = self.store.load_season_targets(job["season"])[:options["limit"]]
            for index, target in enumerate(targets, 1):
                try:
                    await resolver.resolve(target, force=options["force"])
                except Exception as exc:
                    failures.append(f"{target.anime_id} {exc}")
                progress("alias_sync", index, len(targets))
            if failures:
                raise RuntimeError(f"{len(failures)} 部别名同步失败，首个错误 {failures[0]}")

    async def lookup_ip_heat(self, *, anime_id: int | None = None, bgm_id: int | None = None,
                             ip_id: str = "", force: bool = False, cache_only: bool = False) -> dict:
        key = ip_id or anime_id or bgm_id
        by = "ip_id" if ip_id else "anime_id" if anime_id else "bgm_id"
        target = self.store.load_ip_target(key, by=by) if key else None
        if not target:
            raise LookupError("找不到该番剧或 IP")
        ip = target.ip_id
        info = dict(ip_id=ip, ip_name=target.ip_name, anime_id=target.anime_id, bgm_id=target.bgm_id)
        if target.is_sensitive:
            return dict(info, heat=0, cached=False, quality="rule_override")
        if not force or cache_only:
            row = self.store.get_latest_ip_heat(ip, max_age_hours=24)
            if row:
                return dict(info, heat=row["bili_heat"], cached=True, captured_at=row["captured_at"],
                            quality=row["quality"])
        if cache_only or self._stopping:
            raise RuntimeError("后台任务未启用，暂无有效缓存")

        task = self._ip_inflight.get(ip)
        if task is None:
            task = asyncio.create_task(self._engine().compute_ip_heat(ip, save=True))
            self._ip_inflight[ip] = task

            def cleanup(completed):
                self._ip_inflight.pop(ip, None)
                if not completed.cancelled():
                    completed.exception()  # All waiting requests may have disconnected.

            task.add_done_callback(cleanup)
        result = await asyncio.shield(task)
        return {**info, **result, "cached": False, "captured_at": result.get("captured_at") or timeutil.iso()}
