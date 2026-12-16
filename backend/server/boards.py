"""从同一季榜快照生成三栏 PNG 海报。"""
from functools import lru_cache
from io import BytesIO

from backend.heat_index.repository import HeatIndexRepository
from backend.lib import common, config, manual_lists, timeutil
from backend.rank import poster
from backend.rank.season import SeasonContext


def poster_png(repo: HeatIndexRepository, label: str) -> bytes:
    season = SeasonContext.from_label(label)
    board = repo.get_boards(season.db_key)
    if not board:
        return b""

    limit = config.DASHBOARD_RANK_COUNT
    anime = tuple((r["title"], int(r["score"]), manual_lists.ban_status(r["bgm_id"]))
                  for r in board["anime"][:limit])

    def characters(group):
        return tuple((common.split_char_family_name(r["char_raw"]), int(r["score"]), r["anime_raw"])
                     for r in board[group][:limit])

    return _render(board["run_id"], board["as_of"], season.chart_title,
                   anime, characters("male"), characters("female"))


@lru_cache(maxsize=44)
def _render(run_id, as_of, title, anime, males, females) -> bytes:
    # 跑次及展示内容共同决定缓存版本，徽章或角色更名也会触发重绘。
    def cast(rows):
        return [(name, {"score": score, "anime": work}) for name, score, work in rows]

    image = poster.draw_dashboard(
        [(name, {"score": score, "ban": ban}) for name, score, ban in anime],
        cast(males), cast(females), timeutil.parse(as_of) or timeutil.now(), title,
    )
    buf = BytesIO()
    image.save(buf, format="PNG")
    return buf.getvalue()
