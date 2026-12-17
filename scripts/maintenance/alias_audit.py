"""别名体检：跑一季，列出从没贡献过有效视频的别名（角色与 IP 的 alias），供人工删减。

用法（项目目录）：python -m scripts.maintenance.alias_audit 2026年4月
只报告不改库。输出：cache/reports/alias_audit_{季}.txt。
"有效视频" = 进了这一轮精排（角色 / 番剧精排视频）、标题或 tag 里带这个别名的视频。
"""
from __future__ import annotations

import os
import sys

from backend.db_v2.v2_schema import season_key
from scripts.maintenance.season_analysis import OUT_DIR, run_season


def audit(label: str) -> list[str]:
    anime, chars, shares = run_season(label)
    lines = [f"别名体检 {label}"]
    for kind, entries in (("角色", chars), ("IP", anime)):
        lines.append(f"\n【{kind}别名：0 贡献】")
        for entry in entries:
            dead = [term for term, share in shares(entry).items() if share == 0]
            if dead:
                lines.append(f"  {entry.title}（{entry.char_id or entry.ip_id}）: {'、'.join(dead)}")
    return lines


def main(argv: list[str]) -> None:
    if not argv:
        print(__doc__)
        return
    lines = audit(argv[0])
    os.makedirs(OUT_DIR, exist_ok=True)
    path = os.path.join(OUT_DIR, f"alias_audit_{season_key(argv[0])}.txt")
    with open(path, "w", encoding="utf-8") as f:
        f.write("\n".join(lines) + "\n")
    print("\n".join(lines))
    print(f"\n已写入 {path}")


if __name__ == "__main__":
    main(sys.argv[1:])
