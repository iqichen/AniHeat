"""Kizashi 2.0 EM Mixture Cure training & co-evolution lab."""


def training_frame(con, cutoff, *, cohort=False):
    """保留空结果列，并将全 NULL 数值列转成可参与 NumPy 运算的类型。"""
    import pandas as pd
    from backend.db_v2.kizashi_queries import load_kizashi_training_rows, training_columns

    rows = load_kizashi_training_rows(con, as_of=str(cutoff.date()), cohort=cohort)
    frame = pd.DataFrame.from_records(rows, columns=None if rows else training_columns(con))
    for field in ("episodes", "work_volumes", "mal_score", "bili_heat", "pixiv_illusts"):
        frame[field] = pd.to_numeric(frame[field], errors="coerce")
    return frame
