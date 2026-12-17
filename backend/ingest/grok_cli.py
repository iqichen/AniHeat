"""本地数据标注工具共享的 Cursor CLI 适配器。"""
import json
import os
import re
import subprocess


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
    entry = os.environ.get("ANIHEAT_CURSOR_JS")
    prefix = [os.environ.get("NODE_EXE", "node"), entry] if entry else [os.environ.get("ANIHEAT_CURSOR_CLI", "agent")]
    cmd = [
        *prefix,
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
