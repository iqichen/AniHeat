from fastapi.testclient import TestClient

from backend.web.app import create_app


def test_api_meta_and_curve_model_match_published_version():
    client = TestClient(create_app())
    r_meta = client.get("/api/meta")
    assert r_meta.status_code == 200
    model_meta = r_meta.json()["model"]
    assert "metrics" in model_meta and "survival" in model_meta

    r_model = client.get("/api/curve/model")
    assert r_model.status_code == 200
    body = r_model.json()
    assert body == model_meta
    if body.get("version") in ("3.0", "3.2"):
        assert body["protocol"] == "post-finale-v1"
        assert body["horizons"] == [30, 90, 1095]
        assert body["survival"]["kind"] == "monthly_hazard"
        assert "highlights" not in body
        metrics = body["metrics"]
        assert metrics["nOof"] == 350 and metrics["pos"] == 61
        assert metrics["auc"] > .90 and 0 < metrics["brier30"] < metrics["brier90"] < .01
        if body["version"] == "3.0":
            assert 0 < metrics["jointLogloss"] < .05
        else:
            assert body["survival"]["n"] == metrics["nTrain"] > 0
            assert body["features"] == metrics["nFeat"] > 0
            assert 0 < metrics["top15Hits"] <= metrics["top15Slots"]
            assert metrics["top15Precision"] == metrics["top15Hits"] / metrics["top15Slots"]
        return
    assert body["highlights"]["top50Precision"] == model_meta["highlights"]["top50Precision"]
    assert body["highlights"]["highConfHitRate"] >= 0.90
    assert body["highlights"]["lowConfRejectRate"] >= 0.95
    assert body["survival"]["lateShare"] > 0.05
    assert body["survival"]["lateMeanDays"] > 300
