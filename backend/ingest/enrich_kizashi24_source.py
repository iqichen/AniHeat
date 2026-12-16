"""Unbiased Grok 4.7 backfill for Kizashi 2.4 source capacity & status across all 876 manga/LN adaptations:
  - anime.adapted_volumes (float or null): approx number of source volumes adapted in Season 1 (e.g. 3.0, 4.5)
  - anime.source_hiatus_or_axed (0/1): 1 ONLY if the source manga/LN suffered major long hiatus, author illness/death, or abrupt cancellation/axe

Strict anti-leakage: queries ALL 876 in_kizashi=1 manga/LN adaptations uniformly; never mentions sequel labels.
Resumable disk cache under cache/ingest/grok_kizashi24/.
"""
from __future__ import annotations

import argparse
import json
import re
import sqlite3
import subprocess
from concurrent.futures import ThreadPoolExecutor, as_completed
from pathlib import Path

ROOT = Path(__file__).resolve().parents[2]
CACHE_DIR = ROOT / "cache" / "ingest" / "grok_kizashi24"
NODE_EXE = r"D:\Agents\cursor-cli\versions\2026.12.14-b001b4d\node.exe"
INDEX_JS = r"D:\Agents\cursor-cli\versions\2026.12.14-b001b4d\index.js"


def _extract_json(text: str) -> list[dict]:
    cleaned = re.sub(r"```(?:json)?", "", text).strip()
    m = re.search(r"\[[\s\S]*\]", cleaned)
    if not m:
        raise ValueError(f"No JSON array in Grok output: {text[:240]!r}")
    data = json.loads(m.group(0))
    if not isinstance(data, list):
        raise ValueError("Parsed JSON is not a list")
    return data


def _call_grok(prompt: str, model: str, timeout: int = 180) -> str:
    cmd = [
        NODE_EXE, INDEX_JS,
        "-p", "--mode", "ask", "--force", "--trust",
        "--model", model,
        "--output-format", "text",
        "IMPORTANT: Do NOT call any tools, do NOT search the web, do NOT read files. Think briefly and answer from memory ONLY.\n" + prompt,
    ]
    res = subprocess.run(
        cmd, stdin=subprocess.DEVNULL, capture_output=True, text=True,
        encoding="utf-8", errors="replace", timeout=timeout,
    )
    if res.returncode != 0:
        raise RuntimeError(f"Cursor CLI failed ({res.returncode}): {res.stderr[:300]}")
    return res.stdout


def _build_prompt(batch: list[dict]) -> str:
    lines = [
        f"{r['anime_id']} | {r['src']} | {r['name_cn'] or ''} | {r['name_jp'] or ''} | {r['season'] or ''} | eps={r['episodes'] or '?'}"
        for r in batch
    ]
    listing = " ; ".join(lines)
    return (
        "You are an anime/manga/light-novel database expert. For each Season 1 anime adaptation below, provide two objective facts strictly about Season 1 and its source material:\n"
        "1. adapted_volumes (number or null): approximate number of manga/light-novel volumes adapted by Season 1 (e.g. 3, 4.5, 6; null only if impossible to estimate).\n"
        "2. source_hiatus_or_axed (0 or 1): 1 ONLY if the source manga/light-novel suffered a notable long hiatus, author illness/death, or abrupt cancellation/axe (e.g. Houseki no Kuni long hiatus, Rokka no Yuusha hiatus, No Game No Life hiatus, Grimgar/etc. NOT normal completion); otherwise 0.\n\n"
        'Return ONLY a valid JSON array of {"anime_id":int, "adapted_volumes":number|null, "source_hiatus_or_axed":0|1}. No explanation, no markdown.\n\n'
        f"Anime list (anime_id | src | name_cn | name_jp | season | eps): {listing}"
    )


def _run_batch(idx: int, batch: list[dict], model: str) -> tuple[int, list[dict]]:
    cache_file = CACHE_DIR / f"batch_{idx:03d}.json"
    if cache_file.exists():
        return idx, json.loads(cache_file.read_text(encoding="utf-8"))
    out = _call_grok(_build_prompt(batch), model=model)
    parsed = _extract_json(out)
    valid_ids = {r["anime_id"] for r in batch}
    cleaned = []
    for item in parsed:
        aid = item.get("anime_id")
        if isinstance(aid, int) and aid in valid_ids:
            av = item.get("adapted_volumes")
            av = round(float(av), 2) if isinstance(av, (int, float)) and 0.5 <= av <= 100 else None
            cleaned.append({
                "anime_id": aid,
                "adapted_volumes": av,
                "source_hiatus_or_axed": 1 if item.get("source_hiatus_or_axed") else 0,
            })
    cache_file.parent.mkdir(parents=True, exist_ok=True)
    cache_file.write_text(json.dumps(cleaned, ensure_ascii=False, indent=2), encoding="utf-8")
    return idx, cleaned


def main():
    p = argparse.ArgumentParser()
    p.add_argument("--anime-db", default="data/anime.db")
    p.add_argument("--batch-size", type=int, default=35)
    p.add_argument("--workers", type=int, default=6)
    p.add_argument("--model", default="grok-4.7-low")
    args = p.parse_args()

    con = sqlite3.connect(args.anime_db)
    con.row_factory = sqlite3.Row
    rows = [dict(r) for r in con.execute("""
        SELECT a.anime_id, a.name_cn, a.name_jp, a.season, a.episodes,
               COALESCE(a.source_type_override, ip.source_type) AS src
        FROM anime a LEFT JOIN ip ON ip.ip_id = a.ip_id
        WHERE a.in_kizashi = 1
          AND COALESCE(a.source_type_override, ip.source_type) IN ('漫画', '小说')
        ORDER BY a.anime_id
    """)]
    con.close()

    batches = [rows[i:i + args.batch_size] for i in range(0, len(rows), args.batch_size)]
    print(f"[kizashi24] cohort={len(rows)} batches={len(batches)} workers={args.workers}", flush=True)
    all_recs = []
    with ThreadPoolExecutor(max_workers=args.workers) as ex:
        futs = {ex.submit(_run_batch, i, b, args.model): i for i, b in enumerate(batches)}
        for fut in as_completed(futs):
            i = futs[fut]
            try:
                idx, recs = fut.result()
                all_recs.extend(recs)
                print(f"  batch {idx:03d}/{len(batches)} -> {len(recs)} records", flush=True)
            except Exception as exc:
                print(f"  batch {i:03d} FAILED: {exc}", flush=True)

    con = sqlite3.connect(args.anime_db, timeout=30)
    av_cnt, hi_cnt = 0, 0
    for rec in all_recs:
        con.execute(
            "UPDATE anime SET adapted_volumes=?, source_hiatus_or_axed=? WHERE anime_id=?",
            (rec["adapted_volumes"], rec["source_hiatus_or_axed"], rec["anime_id"]),
        )
        if rec["adapted_volumes"] is not None:
            av_cnt += 1
        if rec["source_hiatus_or_axed"]:
            hi_cnt += 1
    con.commit()
    print(f"Applied {len(all_recs)}/{len(rows)} rows (adapted_volumes filled: {av_cnt}, hiatus/axed=1: {hi_cnt})", flush=True)


if __name__ == "__main__":
    main()
