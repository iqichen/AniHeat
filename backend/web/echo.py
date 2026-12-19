"""Read only the data published by AniEcho. No model code runs here."""
import json
import zlib
from backend.lib import manual_lists
from .shared import database, repo


def model_info():
    with database(repo.db_path) as con:
        row = con.execute("SELECT value FROM echo_meta WHERE key='model'").fetchone()
    return json.loads(row[0]) if row else {"name": "Kizashi"}


class PublishedCurves:
    def status(self):
        batch = repo.get_latest_curve_meta()
        return dict(as_of=batch[0], model_version=batch[1]) if batch else None

    def pending(self):
        if not self.status():
            return {"status": "error", "message": "AniEcho 尚未发布预测"}

    def detail_payload(self, bgm_id):
        with database(repo.db_path) as con:
            if not con.execute("PRAGMA table_info(curve_detail)").fetchone():
                return None
            row = con.execute("SELECT payload FROM curve_detail WHERE bgm_id=?", (bgm_id,)).fetchone()
        if not row:
            return None
        body = json.loads(zlib.decompress(row[0]))
        status = manual_lists.ban_status(bgm_id)
        body.update(ban_status=status, ban_label=manual_lists.ban_label(status))
        return body


service = PublishedCurves()
