"""别名体检：跑一季，列出从没贡献过有效视频的别名（角色 character.aliases 与 IP ip.aliases），供人工删减。

用法（项目目录）：python -m maint.alias_audit 2026年4月
只报告不改库。输出：cache/maint/别名体检_{季}.txt。
"有效视频" = 进了这一轮精排（角色 weighted_videos / 番剧精排视频）、标题或 tag 里带这个别名的视频。
"""
from __future__ import annotations

import os
import sys

from maint._run import OUT_DIR, alias_shares, run_season, videos_of
from backend.rank import names_db


def audit(label: str) -> list[str]:
    run = run_season(label)
    lines = [f"别名体检 {label}", "\n【角色别名：0 贡献】"]
    for c in sorted(run.board.chars.values(), key=lambda c: -c.score):
        fixed = [a for a in names_db.char_fixed_aliases(c.char_id) if a and a != c.official_name]
        if not fixed:
            continue
        dead = [a for a, s in alias_shares(videos_of(c.weighted_videos), fixed).items() if s == 0]
        if dead:
            lines.append(f"  {c.official_name}《{c.anime_name}》（{c.char_id}）: {'、'.join(dead)}")
    lines.append("\n【IP 别名：0 贡献】")
    for name, vid_dict in run.anime_videos.items():
        bid = (run.board.catalog.get(name) or {}).get("bgm_id")
        cn, aliases = names_db.ip_cn_and_aliases(bid)
        if not aliases:
            continue
        dead = [a for a, s in alias_shares(videos_of(vid_dict), aliases).items() if s == 0]
        if dead:
            lines.append(f"  {cn or name}（bgm {bid}）: {'、'.join(dead)}")
    return lines


def main(argv: list[str]) -> None:
    if not argv:
        print(__doc__)
        return
    lines = audit(argv[0])
    os.makedirs(OUT_DIR, exist_ok=True)
    path = os.path.join(OUT_DIR, f"别名体检_{argv[0]}.txt")
    with open(path, "w", encoding="utf-8") as f:
        f.write("\n".join(lines) + "\n")
    print("\n".join(lines))
    print(f"\n已写入 {path}")


if __name__ == "__main__":
    main(sys.argv[1:])
