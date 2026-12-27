from datetime import date
import sqlite3

import pytest
from bs4 import BeautifulSoup
from fastapi.testclient import TestClient

from anidb.db_v2.kizashi_queries import load_kizashi_inference_rows
from backend.db_v2.v2_schema import init_v2_db, open_v2
from backend.heat.engine import _window
from backend.heat.store import HeatStore
from backend.lib import timeutil
from backend.web.app import create_app
from backend.web.shared import repo
from anidb.ingest.heat_dates import review, remaining
from anidb.ingest.yuc_calendar import compare, apply, quarter as quarter_for_date


@pytest.fixture
def film(tmp_path):
    path = tmp_path / "anime.db"
    init_v2_db(path)
    with open_v2(path) as db:
        db.executescript("""
            INSERT INTO ip(ip_id,name_cn) VALUES ('ip','星海');
            INSERT INTO anime(anime_id,ip_id,bgm_id,mal_id,name_cn,season,start_date,end_date)
              VALUES(1,'ip',100,101,'星海','2019-01','2019-01-12','2019-01-12');
        """)
    return path


def test_release_is_only_used_for_heat(film, monkeypatch):
    store = HeatStore(film)
    assert store.load_season_targets("2019-01")[0].start_date == "2019-01-12"
    with open_v2(film) as db:
        db.execute("INSERT INTO heat_release VALUES (1,'2019-07-12','cn_cinema','https://example.org','2026-12-19')")
        assert db.execute("SELECT heat_date FROM heat_calendar").fetchone()[0] == "2019-01-12"
        page = BeautifulSoup('<table><tr><td class="movie_title">星海</td><td>2019/7/12上映</td></tr></table>', "html.parser")
        db.execute("UPDATE anime SET type='剧场版'")
        apply(db, compare(db, [('movie', page)]))
    init_v2_db(film)
    with open_v2(film, readonly=True) as db:
        row, = load_kizashi_inference_rows(db)
        assert (row["start_date"], row["season"]) == ("2019-01-12", "2019-01")
    assert not store.load_season_targets("2019-01")
    assert not store.character_targets("2019-01")
    target, = store.load_season_targets("2019-07")
    assert store.character_targets("2019-07") == [target]
    assert store.ip_dates("ip") == [target.start_date] == ["2019-07-12"]
    assert _window(target, date(2019, 7, 1), 1600000000)[0] == timeutil.day_start(date(2019, 6, 12)).timestamp()
    monkeypatch.setattr(repo, "db_path", film)
    with TestClient(create_app(enable_background=False)) as client:
        a = client.get("/api/anime/100").json()["anime"]
        assert (a["startDate"], a["season"]) == ("2019-01-12", "2019-01")
        assert (a["heatDate"], a["heatSeason"], a["heatBasis"]) == ("2019-07-12", "2019-07", "yuc_movie")
        assert a["heatSource"] == "https://yuc.wiki/movie/"


@pytest.mark.parametrize("month,quarter", [(1,1),(3,1),(4,4),(6,4),(7,7),(9,7),(10,10),(12,10)])
def test_quarter_boundaries(film, month, quarter):
    with open_v2(film) as db:
        db.execute("INSERT INTO heat_release VALUES (1,?,'disc_estimate','https://example.org','2026-12-19')",
                   (f"2020-{month:02d}-01",))
        assert db.execute("SELECT heat_season FROM heat_calendar").fetchone()[0] == "2019-01"
        assert quarter_for_date(date(2020, month, 1)) == f"2020-{quarter:02d}"
        with pytest.raises(sqlite3.IntegrityError):
            db.execute("UPDATE heat_release SET available_date='2019-02-29'")
        db.execute("DELETE FROM anime WHERE anime_id=1")
        assert not db.execute("SELECT * FROM heat_release").fetchall()


def test_review_does_not_overwrite_conflicting_evidence(film):
    record = dict(anime_id=1, name_cn="星海", available_date="2019-07-12",
                  basis="cn_cinema", evidence_url="https://example.org/news")
    with open_v2(film) as db:
        db.execute("UPDATE anime SET type='剧场版'")
        assert len(remaining(db)) == 1
        for invalid in (dict(name_cn="同名续作"), dict(evidence_url=""), dict(available_date="2017-07-12")):
            with pytest.raises(ValueError):
                review(db, [{**record, **invalid}])
        with pytest.raises(ValueError):
            review(db, [record, record])
        assert review(db, [record]) == 1
        assert review(db, [record]) == 0
        with pytest.raises(ValueError):
            review(db, [{**record, "available_date": "2019-07-13"}])
        assert not remaining(db)
        assert db.execute("SELECT heat_date FROM heat_calendar").fetchone()[0] == "2019-01-12"


def test_yuc_assigns_listing_season_not_day_quarter(film):
    page = BeautifulSoup("""<table><tr><td>
        <p class="title_cn_r">星海</p><p class="title_jp_r">星の海</p>
        <p class="broadcast_r">12/31先行放送</p>
        </td></tr></table>""", "html.parser")
    with open_v2(film) as db:
        rows = compare(db, [('201901', page), ('201901', page)])
        assert [r["review"] for r in rows] == ["", "duplicate_listing"]
        apply(db, rows)
        assert tuple(db.execute("SELECT heat_date,heat_season FROM heat_calendar").fetchone()) == ("2018-12-31","2019-01")
        db.execute("UPDATE heat_anchor SET basis='bili_discussion', heat_date='2019-01-15'")
        apply(db, rows)
        assert db.execute("SELECT heat_date FROM heat_calendar").fetchone()[0] == "2019-01-15"
        db.execute("INSERT INTO anime(name_cn) VALUES('星海')")
        assert compare(db, [('201901', page)])[0]["review"] == "ambiguous"


def test_late_release_rerun_and_postponement_are_not_auto_applied(film):
    page = BeautifulSoup("".join(
        f'<table><tr><td class="movie_title">星海</td><td>{d}</td></tr></table>'
        for d in ["2019/12/3上映","2020/2/2重映","2019/3/1延期"]), "html.parser")
    with open_v2(film) as db:
        db.execute("UPDATE anime SET type='剧场版'")
        rows = compare(db, [("movie", page)])
        assert [r["review"] for r in rows] == ["late_cinema"]
        apply(db, rows)
        assert not db.execute("SELECT * FROM heat_anchor").fetchall()
