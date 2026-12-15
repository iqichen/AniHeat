"""Batch-enrich anime.story_open and anime.is_split_cour using Grok 4.7 via Cursor CLI.

Strict anti-leakage design:
- Queries unbiased cohorts (all original anime for story_open; all Kizashi anime for is_split_cour).
- Never passes sequel announcement info to Grok.
- Resumable disk cache under cache/ingest/grok_signals/.
"""
from __future__ import annotations

import argparse
import json
import re
import sqlite3
import subprocess
from concurrent.futures import ThreadPoolExecutor, as_completed
from pathlib import Path

import pandas as pd

from kizashi.training import cure

ROOT = Path(__file__).resolve().parents[2]
CACHE_DIR = ROOT / "cache" / "ingest" / "grok_signals"
NODE_EXE = r"D:\Agents\cursor-cli\versions\2026.12.14-b001b4d\node.exe"
INDEX_JS = r"D:\Agents\cursor-cli\versions\2026.12.14-b001b4d\index.js"


def _extract_json(text: str) -> list[dict]:
    # Strip markdown code fences if present
    cleaned = re.sub(r"```(?:json)?", "", text).strip()
    m = re.search(r"\[[\s\S]*\]", cleaned)
    if not m:
        raise ValueError(f"No JSON array found in Grok output: {text[:240]!r}")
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


def _build_prompt(batch: list[dict], mode: str) -> str:
    lines = [
        f"{r['anime_id']} | {r['name_cn'] or ''} | {r['name_jp'] or ''} | {r['season'] or ''} | eps={r['episodes'] or '?'}"
        for r in batch
    ]
    listing = " ; ".join(lines)
    if mode == "original":
        return (
            "You are an anime database expert. For each ORIGINAL TV anime below (Season 1 only), "
            "determine two objective facts strictly from Season 1 itself (do NOT use whether a sequel was later announced as a shortcut):\n"
            "1. story_open (0 or 1): 1 if Season 1 ended with major unresolved plot threads, a cliffhanger, or an obviously open/ongoing story setup; "
            "0 if Season 1 concluded as a self-contained, wrapped-up story (e.g. DARLING in the FRANXX, Yuri!!! on ICE, Akudama Drive, Odd Taxi, Lycoris Recoil self-contained arc, etc.).\n"
            "2. is_split_cour (0 or 1): 1 ONLY if it was officially announced as a split 2-cour (分割2クール / Part 1 / Cour 1) BEFORE or DURING Season 1 broadcast; otherwise 0.\n\n"
            "Return ONLY a valid JSON array with exact integer anime_id, story_open (0/1), is_split_cour (0/1). No explanation, no markdown.\n"
            'Example: [{"anime_id": 123, "story_open": 0, "is_split_cour": 0}]\n\n'
            f"Anime list (anime_id | name_cn | name_jp | season | eps):\n{listing}"
        )
    return (
        "You are an anime database expert. For each TV anime below (Season 1 only), determine ONE objective fact:\n"
        "is_split_cour (0 or 1): 1 ONLY if this anime was officially announced as a split 2-cour (分割2クール / Part 1 / Cour 1) "
        "BEFORE or DURING Season 1's broadcast (e.g., Spy x Family, Mushoku Tensei, 86 Eighty-Six, Gundam Witch from Mercury, "
        "Vanitas, Sacrificial Princess, Netflix pre-ordered multi-cour, etc.). "
        "Set 0 for normal 1-cour/2-cour shows whose Season 2 was only decided/announced after Season 1 aired or never had a split cour.\n\n"
        "Return ONLY a valid JSON array with exact integer anime_id and is_split_cour (0/1). No explanation, no markdown.\n"
        'Example: [{"anime_id": 123, "is_split_cour": 0}]\n\n'
        f"Anime list (anime_id | name_cn | name_jp | season | eps):\n{listing}"
    )


def _run_batch(idx: int, batch: list[dict], mode: str, model: str) -> tuple[int, list[dict]]:
    cache_file = CACHE_DIR / f"{mode}_batch_{idx:03d}.json"
    if cache_file.exists():
        return idx, json.loads(cache_file.read_text(encoding="utf-8"))
    prompt = _build_prompt(batch, mode)
    out = _call_grok(prompt, model=model)
    parsed = _extract_json(out)
    valid_ids = {r["anime_id"] for r in batch}
    cleaned = []
    for item in parsed:
        aid = item.get("anime_id")
        if isinstance(aid, int) and aid in valid_ids:
            rec = {"anime_id": aid, "is_split_cour": 1 if item.get("is_split_cour") else 0}
            if mode == "original":
                rec["story_open"] = 1 if item.get("story_open") else 0
            cleaned.append(rec)
    cache_file.parent.mkdir(parents=True, exist_ok=True)
    cache_file.write_text(json.dumps(cleaned, ensure_ascii=False, indent=2), encoding="utf-8")
    return idx, cleaned


def load_cohort(anime_db: str, index_db: str, as_of: str, mode: str) -> list[dict]:
    df = cure.load_data(anime_db, index_db, pd.Timestamp(as_of))
    if mode == "original":
        sub = df[df["source_type"].fillna("").isin(["原创", "original", "Original"])]
    else:
        sub = df[~df["source_type"].fillna("").isin(["原创", "original", "Original"])]
    bgm_ids = [int(x) for x in sub["bgm_id"].dropna().tolist()]
    con = sqlite3.connect(anime_db)
    con.row_factory = sqlite3.Row
    rows = []
    for i in range(0, len(bgm_ids), 500):
        chunk = bgm_ids[i:i + 500]
        marks = ",".join("?" for _ in chunk)
        rows.extend(dict(r) for r in con.execute(
            f"SELECT anime_id, bgm_id, name_cn, name_jp, season, episodes FROM anime WHERE bgm_id IN ({marks}) ORDER BY anime_id",
            chunk,
        ))
    rows.sort(key=lambda r: r["anime_id"])
    return rows


def apply_to_db(anime_db: str, records: list[dict], mode: str) -> int:
    con = sqlite3.connect(anime_db)
    updated = 0
    for rec in records:
        if mode == "original":
            con.execute(
                "UPDATE anime SET story_open=?, is_split_cour=? WHERE anime_id=?",
                (rec["story_open"], rec["is_split_cour"], rec["anime_id"]),
            )
        else:
            con.execute(
                "UPDATE anime SET is_split_cour=? WHERE anime_id=?",
                (rec["is_split_cour"], rec["anime_id"]),
            )
        updated += 1
    con.commit()
    return updated


def main():
    p = argparse.ArgumentParser()
    p.add_argument("--mode", choices=["original", "non_original", "all"], default="all")
    p.add_argument("--batch-size", type=int, default=25)
    p.add_argument("--workers", type=int, default=4)
    p.add_argument("--model", default="grok-4.7-medium-fast")
    p.add_argument("--as-of", default="2026-12-15")
    p.add_argument("--anime-db", default="data/anime.db")
    p.add_argument("--index-db", default="data/heat_index.db")
    args = p.parse_args()

    modes = ["original", "non_original"] if args.mode == "all" else [args.mode]
    for mode in modes:
        cohort = load_cohort(args.anime_db, args.index_db, args.as_of, mode)
        batches = [cohort[i:i + args.batch_size] for i in range(0, len(cohort), args.batch_size)]
        print(f"[{mode}] cohort={len(cohort)} batches={len(batches)} workers={args.workers}", flush=True)
        all_recs = []
        with ThreadPoolExecutor(max_workers=args.workers) as ex:
            futs = {ex.submit(_run_batch, i, b, mode, args.model): i for i, b in enumerate(batches)}
            for fut in as_completed(futs):
                i = futs[fut]
                try:
                    idx, recs = fut.result()
                    all_recs.extend(recs)
                    print(f"  [{mode}] batch {idx:03d}/{len(batches)} -> {len(recs)} records", flush=True)
                except Exception as exc:
                    print(f"  [{mode}] batch {i:03d} FAILED: {exc}", flush=True)
        n = apply_to_db(args.anime_db, all_recs, mode)
        print(f"[{mode}] applied {n}/{len(cohort)} rows to {args.anime_db}", flush=True)


if __name__ == "__main__":
    main()
