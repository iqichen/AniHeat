"""实体键只作用于建模，训练折和预测行共用同一份归一化结果。"""
import numpy as np
import pandas as pd
import pytest

from kizashi.training import cure, lab
from kizashi.training.entities import (
    normalize_producer, normalize_producers, normalize_studio, normalize_studios,
)


@pytest.mark.parametrize("canonical,alias", [
    ("WIT STUDIO", "Wit Studio, Inc."),
    ("A-1 Pictures", "株式会社Ａ１　Ｐｉｃｔｕｒｅｓ"),
    ("J.C.STAFF", "J.C.Staff"), ("MAPPA", "マッパ"),
    ("Production I.G", "production ig"), ("P.A.WORKS", "P.A. Works"),
    ("MADHOUSE", "マッドハウス"), ("SILVER LINK.", "Silver Link"),
    ("TRIGGER", "Studio Trigger"), ("SUNRISE", "Bandai Namco Filmworks"),
    ("SUNRISE", "サンライズ"), ("Asahi Production", "旭プロダクション"),
    ("Asread", "アスリード"), ("Bibury Animation Studios", "バイブリーアニメーションスタジオ"),
    ("Doga Kobo", "動画工房"), ("Lay-duce", "レイ・デュース"),
    ("LIDENFILMS", "ライデンフィルム"), ("OLM", "OLM Division 3"),
    ("PRA", "ピー・アール・エー"), ("SANZIGEN", "サンジゲン"),
    ("Satelight", "サテライト"), ("Shirogumi", "白組"),
    ("Studio Pierrot", "ぴえろ"), ("Studio Signpost", "スタジオ サインポスト"),
    ("Toei Animation", "東映アニメーション"),
])
def test_studio_aliases(canonical, alias):
    assert normalize_studio(alias) == normalize_studio(canonical) == canonical


def test_joint_credits_are_sets_without_splitting_company_names():
    assert normalize_studios(None) == normalize_studios(" 、 / ") == ()
    expected = ("CloverWorks", "WIT STUDIO")
    assert normalize_studios("Wit Studio Co., Ltd. × CloverWorks、ウィットスタジオ") == expected
    assert normalize_studios("CloverWorks ／ WIT Studio") == expected
    assert normalize_studios("Yostar Pictures、Yostar Pictures") == ("Yostar Pictures",)
    assert len(normalize_studios("E&H production、3xCube、A・C・G・T")) == 3
    assert len(normalize_studios("SUNRISE、SUNRISE BEYOND、BN Pictures")) == 3
    assert len(normalize_studios("BONES、ボンズフィルム、Studio Pierrot、Studio Signpost")) == 4


@pytest.mark.parametrize("canonical,alias", [
    ("KADOKAWA", "Kadokawa"), ("Kodansha", "講談社"), ("Shueisha", "集英社"),
    ("Shogakukan", "小学館"), ("SB Creative", "SBクリエイティブ"),
    ("Square Enix", "Square-Enix"), ("OVERLAP", "Overlap"),
    ("Hobby Japan", "HobbyJapan"), ("Micro Magazine Sha", "Micro Magazine"),
    ("BS11", "Nippon BS Broadcasting"), ("BS Nittele", "BS Nippon"),
    ("Yomiuri TV", "YTV"), ("Animax Broadcast Japan", "Animax"),
    ("Tohokushinsha Film Corporation", "Touhouku Shinsha"),
    ("Kakao piccoma", "Kakao Japan"), ("B ZONE", "Being"),
])
def test_producer_aliases(canonical, alias):
    assert normalize_producer(alias) == normalize_producer(canonical) == canonical
    assert normalize_producers((alias, canonical, "")) == (canonical,)


def test_publisher_history_uses_unique_aliases_and_half_open_dates():
    end = pd.Timestamp("2026-01-01")
    df = pd.DataFrame({
        "sd": end - pd.to_timedelta([1096, 1095, 10, 1, 0, 0, 0], unit="D"),
        "producers": [("Kadokawa",), ("KADOKAWA", "角川"), ("Kadokawa",),
                      ("KADOKAWA",), ("角川",), ("Kadokawa Shoten",), ("KADOKAWA",)],
    })
    novel = pd.Series([True, True, True, False, True, True, True])
    result = lab.publisher_ln_pipeline(df, novel)
    np.testing.assert_allclose(np.expm1(result), [0, 1, 2, 3, 2, 0, 2])
    assert df.producers.iloc[1] == ("KADOKAWA", "角川")


def test_load_and_fold_pool_aliases_without_using_test_rows(monkeypatch):
    today = pd.Timestamp("2026-12-16")
    rows = pd.DataFrame({
        "studio": ["LIDENFILMS", "ライデンフィルム"] + ["MAPPA"] * 8 + ["ライデンフィルム"],
        "producers": [("Kadokawa",), ("角川",)] + [()] * 8 + [("KADOKAWA",)],
        "start_date": "2019-01-01", "end_date": "2019-03-01",
        "s2_announce_date": ["2019-04-01"] * 4 + ["2021-03-10"] + [None] * 5 + ["2026-01-01"],
        "directors": [()] * 11,
    })
    monkeypatch.setattr(cure, "cohort_rows", lambda *_: rows.copy())
    df = cure.load_data("unused", today)
    assert df.studio.tolist() == rows.studio.tolist()
    raw = pd.DataFrame(1., index=df.index, columns=sorted(set(lab.RANKS.values()) |
                       {"is_novel", "production_cost_tier", "jp_commercial_tier"}))
    (train, test, _, tail), state = lab.prepare(df, raw, np.arange(10), np.array([10]), today)
    assert state["studio_counts"] == {"LIDENFILMS": 2, "MAPPA": 8}
    expected = (2 + lab.legacy.ALPHA * .5) / (2 + lab.legacy.ALPHA)
    assert test.studio_te.iat[0] == test.producer_te_mean.iat[0] == expected
    assert test.studio_n_log.iat[0] == pytest.approx(np.log1p(2))
    assert train.studio_n_log.iloc[:2].max() <= np.log1p(1)
    assert tail == lab.estimate_tail(df.iloc[:10], today) != lab.estimate_tail(df, today)
