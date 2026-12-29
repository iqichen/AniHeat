import pytest
from anidb import covers


@pytest.fixture(autouse=True)
def image_database(monkeypatch):
    from backend.web.shared import repo
    monkeypatch.setattr(covers, "catalog_path", lambda: repo.db_path)


@pytest.fixture
def split_catalog(tmp_path, monkeypatch):
    """Exercise the normal three-file entry points without any developer databases."""
    from anidb import access
    from anidb.catalog.fixture import create_fixture
    from backend.db_v2 import v2_schema
    from backend.heat import char_screen, store
    from backend.heat_index import repository
    from backend.lib import db
    from backend.web import shared

    paths = create_fixture(tmp_path / "split")
    for module in (access, db, v2_schema, store, char_screen, repository):
        monkeypatch.setattr(module, "CATALOG", paths.catalog)
    for module in (access, repository, shared):
        monkeypatch.setattr(module, "HEAT", paths.heat)
    for module in (access, shared):
        monkeypatch.setattr(module, "ECHO", paths.echo)
    monkeypatch.setattr(shared.repo, "db_path", paths.catalog)
    monkeypatch.setattr(db, "ANIME_DB", str(paths.catalog))
    monkeypatch.setattr(db, "TRAFFIC_DB", str(tmp_path / "traffic.db"))
    monkeypatch.setattr(db, "WEB_DB", str(tmp_path / "web.db"))
    monkeypatch.setattr(db, "_web_ready", False)
    return paths
