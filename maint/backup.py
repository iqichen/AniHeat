"""数据备份轮转。

用法:
  python -m maint.backup            打包 + 清理
  python -m maint.backup --dry-run  只列出会做什么

1. 打包：data/anime.db、data/web.db、data/talk.db、data/alias_log.db（sqlite 在线备份，保证一致）+ data/settled.json、data/tuning.json
   → data/backups/snapshots/fjsys_data_YYYYMMDD_HHMMSS.tgz，只保留最新 KEEP_SNAPSHOTS 个。
2. 清理 data/backups/ 顶层的零散备份（*.db / *.json）：保留最新 KEEP_LOOSE 个 + 今日产生的全部，其余删除。
   子目录（snapshots/ 等）不动。
"""
from __future__ import annotations

import argparse
import os
import sqlite3
import tarfile
import tempfile
from pathlib import Path
import sys

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
from backend.lib import timeutil  # noqa: E402

ROOT = Path(__file__).resolve().parent.parent
DATA = ROOT / "data"
BACKUPS = DATA / "backups"
SNAP = BACKUPS / "snapshots"
KEEP_SNAPSHOTS = 5
KEEP_LOOSE = 5


def pack(dry: bool) -> Path:
    stamp = timeutil.stamp()
    out = SNAP / f"fjsys_data_{stamp}.tgz"
    if dry:
        return out
    SNAP.mkdir(parents=True, exist_ok=True)
    with tempfile.TemporaryDirectory() as td:
        copies = []
        for name in ("anime.db", "web.db", "talk.db", "alias_log.db"):
            if not (DATA / name).exists():
                continue
            db_copy = Path(td) / name
            src = sqlite3.connect(DATA / name)
            dst = sqlite3.connect(db_copy)
            try:
                src.backup(dst)
            finally:
                dst.close(); src.close()
            copies.append(db_copy)
        tmp = out.with_suffix(".tmp")
        with tarfile.open(tmp, "w:gz") as tar:
            for c in copies:
                tar.add(c, arcname=c.name)
            tar.add(DATA / "settled.json", arcname="settled.json")
            tar.add(DATA / "tuning.json", arcname="tuning.json")
        os.replace(tmp, out)
    return out


def _by_mtime(paths):
    return sorted(paths, key=lambda p: p.stat().st_mtime, reverse=True)


def prune(dry: bool) -> list[Path]:
    gone: list[Path] = []
    snaps = _by_mtime(SNAP.glob("fjsys_data_*.tgz")) if SNAP.exists() else []
    gone += snaps[KEEP_SNAPSHOTS:]
    today = timeutil.today()
    loose = _by_mtime(p for p in BACKUPS.iterdir() if p.is_file() and p.suffix in (".db", ".json"))
    for i, p in enumerate(loose):
        if i < KEEP_LOOSE or timeutil.from_ts(p.stat().st_mtime).date() == today:
            continue
        gone.append(p)
    if not dry:
        for p in gone:
            p.unlink()
    return gone


def main() -> int:
    ap = argparse.ArgumentParser(description="打包数据并轮转旧备份")
    ap.add_argument("--dry-run", action="store_true")
    ap.add_argument("--no-pack", action="store_true", help="只清理不打包")
    a = ap.parse_args()
    if not a.no_pack:
        out = pack(a.dry_run)
        print(("将打包 " if a.dry_run else "已打包 ") + str(out.relative_to(ROOT)))
    gone = prune(a.dry_run)
    freed = sum(p.stat().st_size for p in gone) if a.dry_run else None
    for p in gone:
        print(("将删除 " if a.dry_run else "已删除 ") + str(p.relative_to(ROOT)))
    print(f"共 {len(gone)} 个" + (f"，约 {freed / 1e6:.1f} MB" if freed is not None else ""))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
