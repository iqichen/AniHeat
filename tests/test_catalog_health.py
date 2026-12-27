from backend.db_v2.v2_schema import init_v2_db, open_v2
from scripts.maintenance.health_check import _catalog_warnings


def test_catalog_dates_and_provenance_are_review_only(tmp_path):
    path = tmp_path / "catalog.db"
    init_v2_db(path)
    with open_v2(path) as con:
        con.executescript("""
            INSERT INTO ip(ip_id) VALUES ('empty'),('used');
            INSERT INTO anime(anime_id,ip_id,start_date,end_date) VALUES
              (1,'used','2026-10-01','2026-12-24'),
              (2,'used','2025-07-06','2025-06-29'),
              (3,'used','2026-10-10',NULL),
              (4,'used','2026-10-01','2026-12-19T12:00:00');
            INSERT INTO sequel_label(anime_id,status,s2_announce_date,evidence_url) VALUES
              (1,'unannounced',NULL,NULL),
              (2,'announced','2026-12-20','  '),
              (3,'sequel',NULL,NULL),
              (4,'sequel','2026-12-19','https://example.org/');
        """)
    with open_v2(path, readonly=True) as con:
        warnings = list(_catalog_warnings(con, "2026-12-19"))
        assert [msg.split("ID：")[1] for msg in warnings] == ["empty", "2", "2、3", "2、3"]
        later = list(_catalog_warnings(con, "2026-12-24"))
        assert [msg.split("ID：")[1] for msg in later] == ["empty", "2", "3", "2、3"]
