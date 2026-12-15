"""仅在启用后台时导入。沿用 RankJobs 的事件循环、互斥和排队逻辑。"""
from collections import OrderedDict
import asyncio
import logging

from backend.heat_index import importer
from backend.server.jobs import RankJobs

from .shared import repo, season_key


def update_index(season):
    path = importer.HEAT_DIR / ("deep_heat_" + season_key(season).replace("-", "_") + ".json")
    if path.is_file():
        try:
            importer.import_season_file(path, index_db=repo.index_db, anime_db=repo.anime_db)
        except Exception:
            logging.exception("季度索引更新失败")


class WebJobs(RankJobs):
    def __init__(self):
        super().__init__()
        self.finished = OrderedDict()

    def _complete(self, status, message="", dialog=""):
        # _complete 会立刻切到下一轮，切换前记住本轮的结果。
        with self.mu:
            job = self._current
            self.finished[job.job_id] = dict(
                jobId=job.job_id, season=job.label,
                status="cancelled" if status == "idle" else status,
                message=message, dialog=dialog)
            if len(self.finished) > 200:
                self.finished.popitem(last=False)
        took = super()._complete(status, message, dialog)
        if status == "done":
            asyncio.get_running_loop().run_in_executor(None, update_index, job.label)
        return took

    def items(self):
        with self.mu:
            pending = [self._current, *self._queue]
            active = [dict(jobId=j.job_id, season=j.label, position=i,
                           status="queued" if i else "running")
                      for i, j in enumerate(pending) if j]
            return active + list(reversed(self.finished.values()))


jobs = WebJobs()
