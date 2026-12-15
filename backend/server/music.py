"""背景音乐：项目根目录 music/ 里的音频。每次请求都重新读目录，换歌不用重启。
- /api/music：{tracks, pin?}。tracks 是 [{title, url, bpm}]。只列 .mp3，去掉扩展名就是显示名。约定文件名是「原名 · IP名.mp3」。
- pin：music/开场.txt 里的一行歌名。对上正好一首时带上，打开页面先放这首；没有、空、或对上不止一首就不带。
- music/songs.json：手填的 bpm。按 file 对上文件名。BPM 不现场测，一播放就用这里的。
- /music/<文件名>：音频本体，支持 Range（手机 Safari 播放/拖动需要 206）。"""
from __future__ import annotations

import json
import os
import re
from urllib.parse import quote, unquote

from backend.lib.common import app_dir

EXTS = {".mp3": "audio/mpeg"}  # 只放 mp3
PIN_FILE = "开场.txt"


def music_dir() -> str:
    return os.path.join(app_dir(), "music")


def load_songs() -> dict[str, dict]:
    """songs.json：file → {bpm}。读失败就当没有手填。"""
    path = os.path.join(music_dir(), "songs.json")
    try:
        with open(path, encoding="utf-8") as f:
            data = json.load(f)
    except (OSError, json.JSONDecodeError):
        return {}
    if not isinstance(data, list):
        return {}
    return {item["file"]: item for item in data if isinstance(item, dict) and item.get("file")}


def list_tracks() -> list[dict]:
    d = music_dir()
    if not os.path.isdir(d):
        return []
    songs = load_songs()
    out = []
    for name in sorted(os.listdir(d)):
        stem, ext = os.path.splitext(name)
        if ext.lower() not in EXTS or not os.path.isfile(os.path.join(d, name)):
            continue
        meta = songs.get(name, {})
        title = stem
        row: dict = {"title": title, "url": "/music/" + quote(name)}
        if isinstance(meta.get("bpm"), (int, float)) and meta["bpm"] > 0:
            row["bpm"] = meta["bpm"]
        out.append(row)
    return out


def pinned_title(tracks: list[dict] | None = None) -> str:
    """开场.txt 对上正好一首时返回那首的歌名，否则空串。先认整名，再认包含。"""
    path = os.path.join(music_dir(), PIN_FILE)
    try:
        with open(path, encoding="utf-8") as f:
            needle = f.read().strip()
    except OSError:
        return ""
    if not needle:
        return ""
    rows = list_tracks() if tracks is None else tracks
    exact = [t["title"] for t in rows if t["title"] == needle]
    if len(exact) == 1:
        return exact[0]
    hits = [t["title"] for t in rows if needle in t["title"]]
    return hits[0] if len(hits) == 1 else ""


def playlist() -> dict:
    tracks = list_tracks()
    pin = pinned_title(tracks)
    body: dict = {"tracks": tracks}
    if pin:
        body["pin"] = pin
    return body


def resolve(path: str) -> tuple[str, str] | None:
    """/music/<文件名> → (本地路径, Content-Type)；不在目录里或不是音频就 None。"""
    name = unquote(path[len("/music/"):])
    if "/" in name or "\\" in name or name.startswith("."):
        return None
    ext = os.path.splitext(name)[1].lower()
    full = os.path.join(music_dir(), name)
    if ext not in EXTS or not os.path.isfile(full):
        return None
    return full, EXTS[ext]


def parse_range(header: str | None, size: int) -> tuple[int, int] | None:
    """bytes=a-b / a- / -n → (start, end)；不认识或越界返回 None（按整文件回）。"""
    m = re.fullmatch(r"bytes=(\d*)-(\d*)", (header or "").strip())
    if not m or (not m.group(1) and not m.group(2)):
        return None
    if m.group(1):
        start = int(m.group(1))
        end = min(int(m.group(2)), size - 1) if m.group(2) else size - 1
    else:
        start, end = max(0, size - int(m.group(2))), size - 1
    return (start, end) if start <= end < size else None
