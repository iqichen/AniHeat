from fastapi.testclient import TestClient

from backend.web.app import create_app
from kizashi.version import MODEL_NAME, model_info


def test_model_info_exposes_verified_metrics_and_highlights():
    info = model_info(MODEL_NAME)
    assert info["name"] == "Kizashi"
    assert info["version"] == "2.4"
    assert info["features"] == 15
    assert info["auc"] >= 0.90

    m = info["metrics"]
    assert m["auc"] == info["auc"]
    assert m["brier"] < 0.12
    assert m["logloss"] < 0.36
    assert m["ece10"] < 0.05
    assert m["time23_auc"] > 0.85

    h = info["highlights"]
    assert h["top50_precision"] >= 0.95
    assert h["top100_precision"] >= 0.90
    assert h["high_conf_hit_rate"] >= 0.90
    assert h["low_conf_reject_rate"] >= 0.95

    s = info["survival"]
    assert s["kind"] == "conditional"
    assert 0.05 < s["late_share"] < 0.40
    assert s["late_mean_days"] > 300
    assert info["ensemble"] == ["HistGradientBoosting", "ExtraTrees", "CatBoost"]


def test_model_info_fallback_for_unknown_model_name():
    info = model_info("2.5sequelle_f12_880_860_45.2d")
    assert info["name"] == "Sequelle"
    assert info["auc"] == 0.88
    assert "highlights" not in info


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
