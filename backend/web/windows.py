"""Publish the inference result without reloading the model or recalculating probabilities."""
from kizashi.inference.windows import forecast
from kizashi.version import MODEL_NAME

__all__ = ["forecast", "sync_curve_snapshots"]


def sync_curve_snapshots(repo, result, generation_id):
    rows = []
    for it in result["items"]:
        status = "announced" if it["announced"] else "completed" if it["completed"] else "pending"
        row = dict(bgm_id=it["bgm_id"], status=status, announced=int(it["announced"]),
                   announce_date=it["announce_date"], p_total=it["p_total"],
                   prediction_source=it["prediction_source"], generation_id=generation_id)
        if status == "pending":
            row.update(it["forecast"])
        rows.append(row)
    count = repo.upsert_curve_snapshots(result["today"], MODEL_NAME, rows, replace_batch=True)
    return dict(as_of=result["today"], model_version=MODEL_NAME, generation_id=generation_id, count=count)
