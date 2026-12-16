"""Unbiased Grok 4.7 backfill for Kizashi 2.3 commercial & franchise fundamentals across all in_kizashi=1 anime:
  - is_multimedia_ip (0/1): cross-media idol/music/live/game franchise (BanG Dream, Love Live, IDOLiSH7, B-PROJECT, Tsukiuta, Hypnosis Mic, Uma Musume, etc.)
  - jp_commercial_tier (0..3): Japanese domestic commercial scale of IP/source at S1 broadcast
  - production_cost_tier (1..3): S1 animation production cost/prestige tier (1=low-budget LN/outsourced, 2=standard TV, 3=high-cost prestige/sakuga/3D showcase)

Strict anti-leakage: queries ALL 1,191 in_kizashi=1 shows uniformly; never mentions sequel labels.
Resumable disk cache under cache/ingest/grok_kizashi23/.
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
CACHE_DIR = ROOT / "cache" / "ingest" / "grok_kizashi23"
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
        f"{r['anime_id']} | {r['src'] or '?'} | {r['name_cn'] or ''} | {r['name_jp'] or ''} | {r['season'] or ''} | {r['studio'] or ''}"
        for r in batch
    ]
    listing = " ; ".join(lines)
    return (
        "You are a Japanese anime industry analyst. For each Season 1 TV anime below, score three objective industry facts strictly as of Season 1's broadcast (do NOT use whether a sequel happened later):\n"
        "1. is_multimedia_ip (0 or 1): 1 ONLY if it is part of a Japanese cross-media idol/music/live-concert/mobile-game/stage-play franchise (e.g. BanG Dream!, ARGONAVIS, Love Live!, IDOLiSH7, Hypnosis Mic, B-PROJECT, Tsukiuta, A3!, Ensemble Stars, Uma Musume, D4DJ, Paradox Live, Touken Ranbu, Revue Starlight, Idolmaster, etc.); otherwise 0.\n"
        "2. jp_commercial_tier (0, 1, 2, or 3): Japanese domestic commercial scale of the IP/source around S1 broadcast: 0=niche/obscure, 1=average seasonal anime, 2=strong JP domestic hit (>1M manga/LN circulation or major JP fanbase/goods), 3=megahit (>5M circulation or mainstream JP phenomenon).\n"
        "3. production_cost_tier (1, 2, or 3): Relative S1 animation production cost & schedule burden: 1=low-budget/cheaply-produced/outsourced seasonal (easy to break even), 2=standard TV budget, 3=high-cost prestige/sakuga/heavy-3D showcase (e.g. Houseki no Kuni, Little Witch Academia, DARLING in the FRANXX, Tengoku Daimakyo, Zom 100, 86, Frieren, Jujutsu Kaisen, Violet Evergarden).\n\n"
        "Return ONLY a valid JSON array of {\"anime_id\":int, \"is_multimedia_ip\":0|1, \"jp_commercial_tier\":0|1|2|3, \"production_cost_tier\":1|2|3}. No explanation, no markdown.\n\n"
        f"Anime list: {listing}"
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
            mm = 1 if item.get("is_multimedia_ip") else 0
            jp = int(item.get("jp_commercial_tier", 1))
            jp = max(0, min(3, jp))
            cost = int(item.get("production_cost_tier", 2))
            cost = max(1, min(3, cost))
            cleaned.append({
                "anime_id": aid,
                "is_multimedia_ip": mm,
                "jp_commercial_tier": jp,
                "production_cost_tier": cost,
            })
    cache_file.parent.mkdir(parents=True, exist_ok=True)
    cache_file.write_text(json.dumps(cleaned, ensure_ascii=False, indent=2), encoding="utf-8")
    return idx, cleaned


def main():
    p = argparse.ArgumentParser()
    p.add_argument("--anime-db", default="data/anime.db")
    p.add_argument("--batch-size", type=int, default=40)
    p.add_argument("--workers", type=int, default=6)
    p.add_argument("--model", default="grok-4.7-low")
    args = p.parse_args()

    con = sqlite3.connect(args.anime_db)
    con.row_factory = sqlite3.Row
    rows = [dict(r) for r in con.execute("""
        SELECT a.anime_id, a.name_cn, a.name_jp, a.season, a.studio,
               COALESCE(a.source_type_override, ip.source_type) AS src
        FROM anime a LEFT JOIN ip ON ip.ip_id = a.ip_id
        WHERE a.in_kizashi = 1
        ORDER BY a.anime_id
    """)]
    con.close()

    batches = [rows[i:i + args.batch_size] for i in range(0, len(rows), args.batch_size)]
    print(f"[kizashi23] cohort={len(rows)} batches={len(batches)} workers={args.workers}", flush=True)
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
    for rec in all_recs:
        con.execute(
            "UPDATE anime SET is_multimedia_ip=?, jp_commercial_tier=?, production_cost_tier=? WHERE anime_id=?",
            (rec["is_multimedia_ip"], rec["jp_commercial_tier"], rec["production_cost_tier"], rec["anime_id"]),
        )
    con.commit()
    print(f"Applied {len(all_recs)}/{len(rows)} rows to {args.anime_db}", flush=True)
    print("is_multimedia_ip=1:", con.execute("SELECT COUNT(*) FROM anime WHERE in_kizashi=1 AND is_multimedia_ip=1").fetchone()[0])
    print("jp_commercial_tier:", con.execute("SELECT jp_commercial_tier, COUNT(*) FROM anime WHERE in_kizashi=1 GROUP BY jp_commercial_tier").fetchall())
    print("production_cost_tier:", con.execute("SELECT production_cost_tier, COUNT(*) FROM anime WHERE in_kizashi=1 GROUP BY production_cost_tier").fetchall())


if __name__ == "__main__":
    main()
