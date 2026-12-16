"""Unbiased Grok 4.7 backfill for manga/novel adaptations:
  - anime.adapted_complete (0/1): whether Season 1 adapted the ENTIRE source work to its finale
  - source_work.volumes (int): approximate total volumes for works currently missing volume count

Strict anti-leakage: queries ALL in_kizashi=1 manga/novel adaptations uniformly; never mentions sequel labels.
Resumable disk cache under cache/ingest/grok_source_comp/.
"""
from __future__ import annotations

import argparse
import datetime
import json
import re
import sqlite3
import subprocess
from concurrent.futures import ThreadPoolExecutor, as_completed
from pathlib import Path

ROOT = Path(__file__).resolve().parents[2]
CACHE_DIR = ROOT / "cache" / "ingest" / "grok_source_comp"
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
        "You are an anime/manga/light-novel database expert. For each Season 1 anime adaptation below, provide two objective facts strictly about the source material and Season 1:\n"
        "1. adapted_complete (0 or 1): 1 ONLY if Season 1 adapted the ENTIRE source manga/novel all the way to its final ending (leaving virtually zero unadapted story for a Season 2, e.g. Tomo-chan is a Girl!, Migi & Dali, Kanata no Astra, Banana Fish, Dororo, Horimiya, Taisho Otome Fairy Tale, Pseudo Harem, Erased, Your Lie in April, etc.). Set 0 if unadapted source volumes/chapters remained after Season 1 ended (even if the source later ended or was axed).\n"
        "2. total_volumes (integer or null): approximate total published tankobon / light novel volumes of the source work (integer, e.g. 12; null if web-only/unknown).\n\n"
        "Return ONLY a valid JSON array with exact integer anime_id, adapted_complete (0/1), total_volumes (int or null). No explanation, no markdown.\n"
        'Example: [{"anime_id": 123, "adapted_complete": 0, "total_volumes": 14}]\n\n'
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
            vol = item.get("total_volumes")
            vol = int(vol) if isinstance(vol, (int, float)) and 1 <= vol <= 300 else None
            cleaned.append({
                "anime_id": aid,
                "adapted_complete": 1 if item.get("adapted_complete") else 0,
                "total_volumes": vol,
            })
    cache_file.parent.mkdir(parents=True, exist_ok=True)
    cache_file.write_text(json.dumps(cleaned, ensure_ascii=False, indent=2), encoding="utf-8")
    return idx, cleaned


def main():
    p = argparse.ArgumentParser()
    p.add_argument("--anime-db", default="data/anime.db")
    p.add_argument("--batch-size", type=int, default=30)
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
    print(f"[source_comp] cohort={len(rows)} batches={len(batches)} workers={args.workers}", flush=True)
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

    now = datetime.datetime.now(datetime.timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ")
    con = sqlite3.connect(args.anime_db, timeout=30)
    vol_filled, comp_yes = 0, 0
    next_sid = (con.execute("SELECT MAX(source_id) FROM source_work").fetchone()[0] or 0) + 1
    for rec in all_recs:
        aid = rec["anime_id"]
        ac = rec["adapted_complete"]
        vol = rec["total_volumes"]
        con.execute("UPDATE anime SET adapted_complete=? WHERE anime_id=?", (ac, aid))
        if ac:
            comp_yes += 1
        if vol is not None:
            row = con.execute(
                "SELECT s.source_id, w.volumes FROM anime_source s JOIN source_work w ON w.source_id=s.source_id WHERE s.anime_id=? AND s.is_primary=1",
                (aid,),
            ).fetchone()
            if row:
                if row[1] is None:
                    con.execute("UPDATE source_work SET volumes=? WHERE source_id=?", (vol, row[0]))
                    vol_filled += 1
            else:
                arow = con.execute("SELECT COALESCE(name_jp, name_cn), COALESCE(source_type_override, '') FROM anime WHERE anime_id=?", (aid,)).fetchone()
                if arow:
                    sid = next_sid; next_sid += 1
                    st = "LIGHT_NOVEL" if "小说" in (arow[1] or "") else "MANGA"
                    con.execute(
                        "INSERT INTO source_work (source_id, title, source_type, volumes, verified_at) VALUES (?, ?, ?, ?, ?)",
                        (sid, arow[0], st, vol, now),
                    )
                    con.execute("INSERT OR IGNORE INTO anime_source (anime_id, source_id, is_primary) VALUES (?, ?, 1)", (aid, sid))
                    vol_filled += 1
    con.commit()
    print(f"Applied {len(all_recs)}/{len(rows)} rows (adapted_complete=1: {comp_yes}, missing volumes filled: {vol_filled})", flush=True)


if __name__ == "__main__":
    main()
