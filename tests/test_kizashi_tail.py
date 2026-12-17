"""长尾估计与导出回读。所有模型文件均放在 pytest 临时目录。"""
import pickle
from types import SimpleNamespace

import numpy as np
import pandas as pd
import pytest
from scipy.optimize import minimize

from kizashi.inference import build, shape
from kizashi.training import cure, lab, legacy_shape, legacy_train
from kizashi.training.tail import estimate_tail


TODAY = pd.Timestamp("2026-12-16")


def cohort(followup, delays):
    ed = TODAY - pd.to_timedelta(followup, unit="D")
    return pd.DataFrame(dict(sd=ed - pd.Timedelta(days=90), ed=ed,
                             ad=ed + pd.to_timedelta(delays, unit="D")))


def test_mature_boundary_excess_and_exclusions():
    df = cohort([730, 731, 1500, 729, 2000, 900], [730, 731, 1000, 10, 1800, -1])
    df.loc[4, "sd"] = df.loc[4, "ed"] + pd.Timedelta(days=1)
    assert estimate_tail(df, TODAY) == shape.Tail(.5, (1 + 270) / 2)
    # 训练截止日提前，刚满两年及刚发生的长尾正例均不再可见。
    assert estimate_tail(df, TODAY - pd.Timedelta(days=2)) == shape.Tail(.5, 270.)


def test_censoring_matches_independent_likelihood_and_hides_future_events():
    df = cohort([2000] * 4 + [760, 850, 1300, 2000, 2700],
                [20, 730, 780, 950, 800, None, None, None, None])
    tail = estimate_tail(df, TODAY)
    df.loc[4, "ad"] = pd.NaT
    assert estimate_tail(df, TODAY) == tail
    late, cens = np.array([50, 220]), np.array([30, 120, 570, 1270, 1970])

    def nll(params):
        q, mean = params
        density = q / mean * np.exp(-late / mean)
        survival = 1 - q + q * np.exp(-cens / mean)
        return -np.log(density).sum() - np.log(survival).sum()

    fit = minimize(nll, [.4, 150], method="Nelder-Mead", bounds=[(.001, .999), (1, 3000)])
    assert fit.success
    q, mean = fit.x
    assert tail.late_share == pytest.approx(7 * q / (2 + 7 * q), rel=1e-5)
    assert tail.late_mean_days == pytest.approx(mean, rel=1e-5)
    assert tail.late_share > 2 / 4
    assert tail.late_mean_days > late.mean()


def test_no_observable_tail_falls_back():
    df = cohort([1000, 1000, 100], [730, None, None])
    assert estimate_tail(df, TODAY) == shape.LEGACY_TAIL
    assert estimate_tail(df.iloc[:0], TODAY) == shape.LEGACY_TAIL


@pytest.mark.parametrize("conditional", [False, True])
@pytest.mark.parametrize("legacy", [False, True])
def test_pickle_and_training_inference_agree(tmp_path, conditional, legacy):
    theta = cure.THETA0
    pkg = {"u0": .3}
    z = None
    if conditional:
        pkg["kind"] = "conditional"
        theta = np.r_[theta, .5, -.25]
        z = np.array([[.5, 1.], [-.2, 0.]])
    pkg["theta"] = theta.tolist()
    tail = shape.Tail(29 / 249, 540.) if legacy else shape.Tail(.23, 315.)
    if not legacy:
        pkg.update(tail._asdict())
    path = tmp_path / "shape.pkl"
    path.write_bytes(pickle.dumps(pkg))
    curve = shape.load(path)
    lengths = np.array([0., 84.])
    actual = build.remain_share(curve, lengths, 2000, z)
    expected = lab.survival(theta, lengths, np.arange(2001)[:, None], z, tail)
    np.testing.assert_allclose(actual, expected.T)
    assert (np.diff(actual) <= 1e-12).all()
    for row, length in zip(actual, lengths.astype(int)):
        assert (row[:length + 1] == 1.).all()
        assert row[length + 730] == tail.late_share
        assert row[length + 730 + int(tail.late_mean_days)] == pytest.approx(tail.late_share / np.e)


@pytest.mark.parametrize("share,mean", [(-.1, 10), (1.1, 10), (.2, 0), (.2, np.inf), (np.nan, 1)])
def test_invalid_tail_rejected(share, mean):
    with pytest.raises(ValueError, match="长尾"):
        shape.Curve(cure.THETA0, .5, late_share=share, late_mean_days=mean)


def test_both_legacy_exports_estimate_before_cut(monkeypatch):
    df = cohort([1500] * 3, [10, 730, 800])
    df = df.assign(start_date=df.sd, end_date=df.ed, s2_announce_date=df.ad,
                   mal_id=[1, 2, 3], status="sequel")
    scores = dict.fromkeys(df.mal_id, .4)
    monkeypatch.setattr(legacy_shape, "load_seq", lambda: scores)
    monkeypatch.setattr(legacy_shape, "fit_fixed", lambda df, p: (cure.THETA0, -1.))
    for pkg in (legacy_shape.train_fixed(df.to_dict("records"), TODAY),
                legacy_train.refit_shape(df, scores, TODAY)[0]):
        assert pkg["n"] == 2
        assert pkg["late_share"] == 1 / 3
        assert pkg["late_mean_days"] == 70.


@pytest.mark.parametrize("trainer", [lab, cure])
def test_promote_uses_fitted_tail_in_both_artifacts(tmp_path, monkeypatch, trainer):
    df = cohort([2000] * 12, [10, 20, 30, 40, 730, 830] + [None] * 6)
    df = df.assign(mal_id=np.arange(len(df)), L=90, studios=[()] * len(df),
                   producers=[()] * len(df), directors=[()] * len(df))
    raw = pd.DataFrame(1., index=df.index, columns=sorted(set(lab.RANKS.values()) |
                       {"is_novel", "production_cost_tier", "jp_commercial_tier"}))
    expected = estimate_tail(df, TODAY)
    assert expected != shape.LEGACY_TAIL

    def fit_em(cfg, x, event, t, length, tail):
        assert tail == expected
        return [], cure.THETA0, np.full(len(x), .5), [{"loglik": -1.}]

    monkeypatch.setattr(trainer, "HERE", tmp_path / "training")
    monkeypatch.setattr(trainer, "fit_em", fit_em)
    args = SimpleNamespace(write_version=False, promote="auto")
    p = np.full(len(df), .5)
    if trainer is lab:
        row = dict(config=dict(cols=["studio_te"], weights={"lr": 1.}),
                   predictions=dict(oof_ever=p), oof_ever=dict(auc=.6, brier=.2))
        result = lab.promote(df, raw, TODAY, args, dict(winner="test", results={"test": row}))
    else:
        name = "cure_pure_hgb"
        report = dict(winner=name, oof=dict(results={name: dict(auc_all=.6, brier=.2)}))
        result = cure.promote(df, raw, TODAY, args, report, {name: p})

    path = tmp_path / "weights"
    curve = shape.load(path / "shape.pkl")
    assert (curve.late_share, curve.late_mean_days) == expected
    bundle = pickle.loads((path / (result["name"] + "_models.pkl")).read_bytes())
    assert bundle["shape"] == result["shape"] == pickle.loads((path / "shape.pkl").read_bytes())
