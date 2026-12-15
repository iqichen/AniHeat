"""粗算 music/ 里每首 mp3 的 BPM，并把整首响度用固定增益拉到 -14 LUFS。

默认只打印，不改任何文件。

响度只对齐歌与歌：测整首综合响度，加一个固定增益，不压平歌里面的强弱。
增益会把真峰值顶过 -1.5 dBTP 时少加一点。mp3 再编码会损一点音质，
所以写入时先把原文件复制到 music/备份/，已有备份不覆盖。

BPM 用开头能量的自相关粗算，半倍和两倍一并打出来。songs.json 里已经
手填的 bpm 一律不改。检测经常差一倍，对过网上曲速的数以手填为准。

用法（在仓库根目录）：
    python music/整理曲目.py
    python music/整理曲目.py --apply
"""

import argparse
import array
import json
import math
import shutil
import subprocess
import sys
from pathlib import Path

TARGET_LUFS = -14.0
PEAK_LIMIT = -1.5
GAIN_SKIP = 0.05
BPM_MIN = 70
BPM_MAX = 200
SAMPLE_RATE = 11025
HOP = 128

ROOT = Path(__file__).resolve().parent
SONGS = ROOT / "songs.json"
BACKUP = ROOT / "备份"


def ffmpeg():
    found = shutil.which("ffmpeg")
    if not found:
        sys.exit("找不到 ffmpeg，先装好并加进 PATH。")
    return found


def run(cmd):
    return subprocess.run(cmd, capture_output=True)


def measure(path, ff):
    """第一遍只读 loudnorm 打出来的输入响度和真峰值，不写文件。"""
    proc = run([
        ff, "-hide_banner", "-nostats", "-i", str(path),
        "-af", "loudnorm=I=-14:TP=-1.5:LRA=20:print_format=json",
        "-f", "null", "-",
    ])
    text = proc.stderr.decode("utf-8", "replace")
    start = text.rfind("{")
    end = text.rfind("}")
    if start < 0 or end < start:
        raise RuntimeError("没有测到响度")
    data = json.loads(text[start:end + 1])
    loud = float(data["input_i"])
    peak = float(data["input_tp"])
    if not math.isfinite(loud) or not math.isfinite(peak):
        raise RuntimeError("响度不是有限值")
    return loud, peak


def planned_gain(loud, peak):
    gain = TARGET_LUFS - loud
    limited = peak + gain > PEAK_LIMIT
    if limited:
        gain = PEAK_LIMIT - peak
    return gain, limited


def apply_gain(path, gain, ff):
    BACKUP.mkdir(exist_ok=True)
    backup = BACKUP / path.name
    if not backup.exists():
        shutil.copy2(path, backup)
    tmp = path.with_suffix(".norm.mp3")
    proc = run([
        ff, "-y", "-hide_banner", "-loglevel", "error",
        "-i", str(path),
        "-map", "0:a:0", "-map_metadata", "0",
        "-af", f"volume={gain:.2f}dB",
        "-c:a", "libmp3lame", "-q:a", "0",
        str(tmp),
    ])
    if proc.returncode != 0 or not tmp.exists():
        tmp.unlink(missing_ok=True)
        err = proc.stderr.decode("utf-8", "replace").strip()
        raise RuntimeError(err or "转码失败")
    tmp.replace(path)


def decode(path, ff):
    proc = run([
        ff, "-hide_banner", "-loglevel", "error",
        "-i", str(path), "-ac", "1", "-ar", str(SAMPLE_RATE),
        "-f", "s16le", "-",
    ])
    if proc.returncode != 0 or not proc.stdout:
        raise RuntimeError("解码失败")
    raw = proc.stdout[:len(proc.stdout) // 2 * 2]
    samples = array.array("h")
    samples.frombytes(raw)
    return samples


def estimate_bpm(samples):
    """帧能量的上升沿做自相关，在 70–200 里找最强的周期，并给出半倍、两倍。"""
    n = len(samples) // HOP
    if n < 8:
        raise RuntimeError("太短，算不出 BPM")
    env = []
    prev = 0.0
    for i in range(n):
        chunk = samples[i * HOP:(i + 1) * HOP]
        energy = math.sqrt(sum(v * v for v in chunk) / HOP)
        env.append(max(0.0, energy - prev))
        prev = energy
    mean = sum(env) / len(env)
    env = [v - mean for v in env]

    def corr(lag):
        i0 = int(lag)
        frac = lag - i0
        width = len(env) - i0 - 1
        if width < 8:
            return 0.0
        acc = 0.0
        for i in range(width):
            acc += env[i] * ((1 - frac) * env[i + i0] + frac * env[i + i0 + 1])
        return acc / width

    frame = HOP / SAMPLE_RATE
    best_bpm = BPM_MIN
    best = -1e300
    for bpm in range(BPM_MIN, BPM_MAX + 1):
        lag = 60 / bpm / frame
        score = corr(lag) + 0.5 * corr(lag * 2)
        if score > best:
            best = score
            best_bpm = bpm
    half = best_bpm / 2
    double = best_bpm * 2
    return best_bpm, half, double


def load_songs():
    if not SONGS.exists():
        return []
    data = json.loads(SONGS.read_text(encoding="utf-8"))
    if not isinstance(data, list):
        raise RuntimeError("songs.json 不是列表")
    return data


def hand_bpm(songs, name):
    for row in songs:
        if row.get("file") == name and isinstance(row.get("bpm"), (int, float)) and row["bpm"] > 0:
            return row["bpm"]
    return None


def relate(hand, bpm, half, double):
    if hand is None:
        return "没有手填"
    if abs(hand - bpm) <= 2:
        return "和手填一致"
    if abs(hand - half) <= 2 or abs(hand - double) <= 2:
        return "和手填差一倍，保留手填"
    return "和手填差得多，保留手填"


def main():
    if hasattr(sys.stdout, "reconfigure"):
        sys.stdout.reconfigure(encoding="utf-8")
    parser = argparse.ArgumentParser(description="粗算 BPM，并把响度对齐到 -14 LUFS")
    parser.add_argument("--apply", action="store_true", help="按算好的固定增益重写 mp3，原件进 music/备份/")
    args = parser.parse_args()

    ff = ffmpeg()
    songs = load_songs()
    files = sorted(p for p in ROOT.glob("*.mp3") if p.is_file())
    if not files:
        sys.exit("music/ 里没有 mp3")

    print(f"{'文件':<36} {'现响度':>8} {'峰值':>8} {'增益':>8} {'改后':>8} {'手填':>6} {'粗算':>6} 对照")
    for path in files:
        try:
            loud, peak = measure(path, ff)
            gain, limited = planned_gain(loud, peak)
            bpm, half, double = estimate_bpm(decode(path, ff))
        except (RuntimeError, ValueError, json.JSONDecodeError) as exc:
            print(f"{path.name}  失败：{exc}")
            continue
        hand = hand_bpm(songs, path.name)
        note = relate(hand, bpm, half, double)
        if limited:
            note += "；峰值到顶，增益减小"
        hand_text = "-" if hand is None else f"{hand:g}"
        print(
            f"{path.name:<36} {loud:8.1f} {peak:8.1f} {gain:8.2f} {loud + gain:8.1f}"
            f" {hand_text:>6} {bpm:6d} {note}（半 {half:g} / 倍 {double:g}）"
        )
        if not args.apply or abs(gain) < GAIN_SKIP:
            continue
        try:
            apply_gain(path, gain, ff)
            print(f"  已写入，原件在 {BACKUP.name}/{path.name}")
        except RuntimeError as exc:
            print(f"  写入失败：{exc}")


if __name__ == "__main__":
    main()
