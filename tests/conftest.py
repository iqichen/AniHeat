import pytest
from anidb import covers


@pytest.fixture(autouse=True)
def image_database(monkeypatch):
    from backend.web.shared import repo
    monkeypatch.setattr(covers, "catalog_path", lambda: repo.db_path)
