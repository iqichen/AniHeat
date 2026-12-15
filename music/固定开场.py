"""把打开页面后的第一首歌钉住。换一首、播完仍是随机。

写本目录的开场.txt。服务每次列曲目都读，不用重启，也不改前端包。

  python music/固定开场.py "Ave Mujica"
  python music/固定开场.py --clear

歌名按文件名去掉 .mp3 之后包含这几个字来对。对上多首或一首都没有就不动。
--clear 删掉开场.txt。
"""
from __future__ import annotations

import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parent
PIN = ROOT / "开场.txt"


def titles() -> list[str]:
    return sorted(p.stem for p in ROOT.glob("*.mp3") if p.is_file())


def pin(needle: str) -> None:
    needle = needle.strip()
    if not needle:
        raise SystemExit("要给出歌名里的几个字")
    hits = [title for title in titles() if needle in title]
    if len(hits) != 1:
        raise SystemExit("歌名要对上正好一首，现在是：" + ("、".join(hits) or "没有"))
    PIN.write_text(hits[0] + "\n", encoding="utf-8")
    print(f"第一首钉成 {hits[0]}，刷新页面后生效")


def clear() -> None:
    if PIN.is_file():
        PIN.unlink()
        print("已改回随机开场")
    else:
        print("现在就是随机开场")


def main() -> None:
    if len(sys.argv) != 2:
        raise SystemExit("用法：固定开场.py <歌名里的几个字>    或    固定开场.py --clear")
    if sys.argv[1] == "--clear":
        clear()
    else:
        pin(sys.argv[1])


if __name__ == "__main__":
    main()
