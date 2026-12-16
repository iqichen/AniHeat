"""只在 tmp_path 下创建 V2 库和备份，不依赖本机的 anime.db。"""
import json
import sqlite3

import pytest

from backend.db_v2.v2_schema import init_v2_db, open_v2
from backend.ingest import apply_p0_grok as grok


URL = "https://example.org/news"


def label(aid=216, action="mark_sequel", day="2023-01-01", **extra):
    row = dict(anime_id=aid, action=action, real_sequel=True, sequel_format="TV",
               real_s2_announce_date=day, evidence_url=URL, reason_cn="核查说明")
    return {**row, **extra}


def volume(aid=2339, av=3.5, sv=9, complete=0, hiatus=1):
    return dict(anime_id=aid, adapted_volumes=av, source_volumes=sv,
                adapted_complete=complete, source_hiatus_or_axed=hiatus, evidence_url=URL)


@pytest.fixture
def catalog(tmp_path):
    path = tmp_path / "anime.db"
    init_v2_db(path)
    with open_v2(path) as con:
        # 生产库在基础 V2 schema 上追加的 2.4 特征列。
        con.executescript("""
            ALTER TABLE anime ADD COLUMN adapted_volumes REAL;
            ALTER TABLE anime ADD COLUMN adapted_complete INTEGER;
            ALTER TABLE anime ADD COLUMN source_hiatus_or_axed INTEGER;
            INSERT INTO ip(ip_id,source_type) VALUES('ip','漫画');
        """)
        ids = [28, 179, 216, 275, 520, 850, 1047, 1353, 1596, 1862, 2220, 2334,
               2338, 2339, 2425, 2426]
        con.executemany("""
            INSERT INTO anime(anime_id,ip_id,name_jp,name_cn,adapted_complete,source_hiatus_or_axed)
            VALUES(?,'ip','日本語','中文',0,0)
        """, [(aid,) for aid in ids])
        con.execute("""
            INSERT INTO sequel_label(anime_id,status,updated_at)
            SELECT anime_id,'unannounced','old' FROM anime
        """)
    return path


def get(path, query):
    with open_v2(path, readonly=True) as con:
        return [tuple(row) for row in con.execute(query)]


def test_preview_backup_and_replay(catalog, capsys):
    initial = catalog.read_bytes()
    labels, vols = [label()], [volume()]
    assert grok.run(catalog, labels, vols) == 4
    assert "dry-run" in capsys.readouterr().out
    assert catalog.read_bytes() == initial
    folder = catalog.parent / "backups"
    assert not folder.exists()
    assert grok.run(catalog, labels, vols, apply=True) == 4
    first = folder / "anime_v2_pre_p0_grok_20261216.db"
    query = "SELECT status,updated_at FROM sequel_label WHERE anime_id=216"
    assert get(first, query) == [("unannounced", "old")]
    assert get(first, "SELECT * FROM source_work") == []
    changed = get(catalog, query)
    assert changed[0][0] == "sequel" and changed[0][1] != "old"
    assert grok.run(catalog, labels, vols, apply=True) == 0
    assert get(catalog, query) == changed
    assert len(list(folder.glob("anime_v2_pre_p0_grok_20261216_*.db"))) == 1
    assert get(first, query) == [("unannounced", "old")]
    assert get(catalog, "PRAGMA integrity_check") == [("ok",)]
    assert not get(catalog, "PRAGMA foreign_key_check")
    assert "changes=0" in capsys.readouterr().out


def test_protect_excluded_split_and_unlisted(catalog):
    with open_v2(catalog) as con:
        con.execute("UPDATE anime SET in_kizashi=0 WHERE anime_id IN (1862,216)")
        con.execute("UPDATE anime SET is_split_cour=1 WHERE anime_id=275")
    rows = [label(aid) for aid in (216, 275, 520, 1596, 1862)]
    rows.append(label(28, "mark_split_cour", None, real_sequel=False, sequel_format=None))
    assert grok.run(catalog, rows, [], apply=True) == 2
    assert get(catalog, "SELECT anime_id FROM anime WHERE is_split_cour ORDER BY 1") == [
        (28,), (275,), (1596,)]
    assert get(catalog, "SELECT anime_id FROM anime WHERE NOT in_kizashi ORDER BY 1") == [(216,), (1862,)]
    assert get(catalog, "SELECT DISTINCT status,updated_at FROM sequel_label") == [("unannounced", "old")]


def test_approved_positives_and_pending_release(catalog):
    days = {216: "2016-12-29", 275: "2017-03-29", 850: "2020-06-02",
            1353: "2023-07-16", 2220: "2025-01-01", 2334: "2026-12-16"}
    rows = [label(aid, day=day) for aid, day in days.items()]
    rows[0]["sequel_format"] = "OVA_CONTINUATION"
    assert grok.run(catalog, rows, [], apply=True) == 6
    assert get(catalog, """
        SELECT anime_id,status,s2_announce_date,announce_kind,evidence_url,verified_at,note
        FROM sequel_label WHERE status!='unannounced' ORDER BY anime_id
    """) == [(aid, "sequel" if aid in (216, 275, 850) else "announced", day,
             "OVA_CONTINUATION" if aid == 216 else "TV", URL, "2026-12-16", "核查说明")
            for aid, day in days.items()]


def test_fix_date_and_keep(catalog):
    with open_v2(catalog) as con:
        con.execute("UPDATE sequel_label SET status='announced',s2_announce_date='2020-01-01'")
        con.execute("UPDATE sequel_label SET evidence_url='existing' WHERE anime_id=520")
    rows = [label(179, "fix_date", "2024-02-29"), label(1047, "keep"),
            label(520, "keep"), label(28, "keep", evidence_url="")]
    assert grok.run(catalog, rows, [], apply=True) == 3
    assert get(catalog, """
        SELECT anime_id,status,s2_announce_date,evidence_url,verified_at,note,updated_at='old'
        FROM sequel_label WHERE anime_id IN (28,179,520,1047) ORDER BY anime_id
    """) == [
        (28, "announced", "2020-01-01", None, None, None, 1),
        (179, "announced", "2024-02-29", URL, grok.VERIFIED, "核查说明", 0),
        (520, "announced", "2020-01-01", "existing", grok.VERIFIED, None, 1),
        (1047, "announced", "2020-01-01", URL, grok.VERIFIED, None, 1),
    ]


@pytest.mark.parametrize("day", ["2026-02-29", "2026-12-17", "20260101", "2026-1-01", None, 1])
@pytest.mark.parametrize("action", ["fix_date", "mark_sequel"])
def test_reject_bad_date(catalog, action, day):
    with pytest.raises(ValueError, match="aid=216"):
        grok.run(catalog, [label(216, action, day)], [], apply=True)
    assert not (catalog.parent / "backups").exists()


@pytest.mark.parametrize("bad", [
    label(action="typo"), label(real_sequel=False), label(real_sequel=1), label(sequel_format=None),
    label(evidence_url="file:///test"), label(reason_cn=" "), label(True), label(extra_field=1),
    volume(av=True), volume(av=0), volume(av=50.01), volume(av=float("nan")), volume(av="2"),
    volume(sv=0), volume(sv=201), volume(sv=1.5), volume(sv=False), volume(complete=2),
    volume(hiatus=True),
])
def test_invalid_input_fails_before_backup(catalog, bad):
    labels, vols = ([bad], []) if "action" in bad else ([label()], [bad])
    with pytest.raises(ValueError):
        grok.run(catalog, labels, vols, apply=True)
    assert not (catalog.parent / "backups").exists()


def test_invalid_files_and_duplicate_ids(tmp_path):
    file = tmp_path / "grok_p0_labels_results.json"
    file.write_text(json.dumps([label()]), encoding="utf-8")
    with pytest.raises(ValueError, match="77"):
        grok.load_reports(tmp_path)
    file.write_text('[{"anime_id":1,"anime_id":2}]', encoding="utf-8")
    with pytest.raises(ValueError, match="重复 JSON"):
        grok.load_reports(tmp_path)
    with pytest.raises(ValueError, match="重复 anime_id"):
        grok.run(tmp_path / "missing.db", [], [volume(), volume()])


def test_only_batch_or_null_and_create_primary(catalog):
    with open_v2(catalog) as con:
        con.execute("UPDATE anime SET adapted_volumes=1 WHERE anime_id<>216")
        con.execute("UPDATE anime SET name_jp=NULL WHERE anime_id=216")
    rows = [volume(aid, av=50, sv=200, complete=1) for aid in (216, 2338, 2339, 2425, 2426)]
    grok.run(catalog, [], rows, apply=True)
    assert get(catalog, """
        SELECT anime_id,adapted_volumes,adapted_complete,source_hiatus_or_axed
        FROM anime WHERE anime_id=216 OR anime_id>=2338 ORDER BY anime_id
    """) == [(216, 50, 1, 1), (2338, 1, 0, 0), (2339, 50, 1, 1), (2425, 50, 1, 1), (2426, 1, 0, 0)]
    assert get(catalog, """
        SELECT title,source_type,volumes,w.evidence_url,w.verified_at,is_primary
        FROM source_work w JOIN anime_source USING(source_id) ORDER BY anime_id
    """) == [(title, "漫画", 200, URL, grok.VERIFIED, 1) for title in ["中文"] + ["日本語"] * 4]


def test_preserve_existing_source_and_secondary(catalog):
    with open_v2(catalog) as con:
        con.executescript("""
            INSERT INTO source_work(source_id,title,volumes,evidence_url)
            VALUES(1,'A',NULL,'old'),(2,'B',NULL,NULL),(3,'C',5,NULL),(4,'D',NULL,NULL);
            INSERT INTO anime_source(anime_id,source_id,is_primary)
            VALUES(216,1,1),(216,2,0),(275,3,1),(520,4,1);
        """)
    rows = [volume(aid, av=None, sv=1) for aid in (216, 275, 520)]
    assert grok.run(catalog, [], rows, apply=True) == 2
    assert get(catalog, "SELECT volumes,evidence_url,verified_at FROM source_work ORDER BY source_id") == [
        (1, "old", grok.VERIFIED), (None, None, None), (5, None, None), (1, URL, grok.VERIFIED)]
    assert get(catalog, "SELECT DISTINCT source_hiatus_or_axed FROM anime") == [(0,)]


@pytest.mark.parametrize("day", ["2020-01-01", "2026-01-01"])
def test_complete_checks_new_positive_in_same_transaction(catalog, capsys, day):
    grok.run(catalog, [label(day=day)], [volume(216, sv=None, complete=1)], apply=True)
    assert "warning aid=216" in capsys.readouterr().out
    assert get(catalog, """
        SELECT adapted_volumes,adapted_complete,source_hiatus_or_axed FROM anime WHERE anime_id=216
    """) == [(3.5, 0, 1)]
    assert not get(catalog, "SELECT * FROM source_work")


def test_volume_conflicts_input_and_persisted(catalog, capsys):
    with open_v2(catalog) as con:
        con.executescript("""
            INSERT INTO source_work(source_id,title,volumes) VALUES(1,'A',2);
            INSERT INTO anime_source(anime_id,source_id) VALUES(216,1);
            UPDATE anime SET adapted_volumes=3 WHERE anime_id=275;
        """)
    rows = [volume(216, av=3, sv=5), volume(275, av=None, sv=2),
            volume(2339, av=2.51, sv=2), volume(2425, av=2.5, sv=2)]
    assert grok.run(catalog, [], rows, apply=True) == 3
    output = capsys.readouterr().out
    for aid in (216, 275, 2339):
        assert f"warning aid={aid} 卷数冲突" in output
    assert get(catalog, "SELECT anime_id,adapted_volumes FROM anime WHERE adapted_volumes IS NOT NULL "
                        "ORDER BY 1") == [(275, 3), (2425, 2.5)]
    assert get(catalog, "SELECT anime_id FROM anime_source ORDER BY 1") == [(216,), (2425,)]


def test_late_failure_rolls_back_both_files(catalog):
    with open_v2(catalog) as con:
        con.executescript("""
            CREATE TRIGGER fail_link BEFORE INSERT ON anime_source
            BEGIN SELECT RAISE(ABORT, 'link failed'); END;
        """)
    with pytest.raises(sqlite3.IntegrityError, match="link failed"):
        grok.run(catalog, [label()], [volume()], apply=True)
    assert not get(catalog, "SELECT * FROM source_work")
    assert get(catalog, "SELECT DISTINCT status FROM sequel_label") == [("unannounced",)]


def test_backup_includes_committed_wal(catalog):
    with open_v2(catalog) as con:
        con.execute("PRAGMA wal_autocheckpoint=0")
        con.execute("UPDATE sequel_label SET note='before' WHERE anime_id=216")
        con.commit()
        assert catalog.with_suffix(".db-wal").stat().st_size > 0
        grok.run(catalog, [label()], [], apply=True)
        query = "SELECT note FROM sequel_label WHERE anime_id=216"
        backup = catalog.parent / "backups" / "anime_v2_pre_p0_grok_20261216.db"
        assert get(backup, query) == [("before",)]
        assert get(catalog, query) == [("核查说明",)]


def test_split_preserves_existing_positive(catalog, capsys):
    with open_v2(catalog) as con:
        con.execute("UPDATE sequel_label SET status='sequel' WHERE anime_id=28")
    row = label(28, "mark_split_cour", None, real_sequel=False, sequel_format=None)
    assert grok.run(catalog, [row], [], apply=True) == 1
    assert "warning aid=28" in capsys.readouterr().out
    assert get(catalog, "SELECT is_split_cour,status FROM anime JOIN sequel_label USING(anime_id) "
                        "WHERE anime_id=28") == [(1, "sequel")]


@pytest.mark.parametrize("correct_batch", [False, True])
def test_shared_work_checks_final_progress(catalog, capsys, correct_batch):
    with open_v2(catalog) as con:
        con.executescript("""
            INSERT INTO source_work(source_id,title) VALUES(1,'Shared');
            INSERT INTO anime_source(anime_id,source_id) VALUES(216,1),(2339,1);
            UPDATE anime SET adapted_volumes=12 WHERE anime_id=2339;
        """)
    rows = [volume(216, av=None, sv=5)]
    if correct_batch:
        rows.append(volume(2339, av=4, sv=None))
    grok.run(catalog, [], rows, apply=True)
    if not correct_batch:
        assert "warning aid=216" in capsys.readouterr().out
    assert get(catalog, "SELECT volumes FROM source_work") == [(5 if correct_batch else None,)]
    assert grok.run(catalog, [], rows, apply=True) == 0
