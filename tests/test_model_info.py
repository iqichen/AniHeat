from fastapi.testclient import TestClient

from backend.web.app import create_app


def test_api_meta_and_curve_model_include_highlights():
    client = TestClient(create_app())
    r_meta = client.get("/api/meta")
    assert r_meta.status_code == 200
    model_meta = r_meta.json()["model"]
    assert "metrics" in model_meta and "highlights" in model_meta and "survival" in model_meta

    r_model = client.get("/api/curve/model")
    assert r_model.status_code == 200
    body = r_model.json()
    assert body["highlights"]["top50Precision"] == model_meta["highlights"]["top50Precision"]
    assert body["highlights"]["highConfHitRate"] >= 0.90
    assert body["highlights"]["lowConfRejectRate"] >= 0.95
    assert body["survival"]["lateShare"] > 0.05
    assert body["survival"]["lateMeanDays"] > 300
