"""不写入网站数据的上线检查，默认只访问本机服务。"""
import argparse
import json
from pathlib import Path
import re
import time
from urllib.error import HTTPError
from urllib.request import Request, urlopen

from backend.version import APP_VERSION


def check(base, *, admin=False, preview=False):
    if preview and (admin or not re.fullmatch(r"http://127[.]0[.]0[.]1:[0-9]+", base)):
        raise ValueError("预览检查仅适用于本机非管理员模式")
    def fetch(path, *, token=None):
        headers = {"Authorization": "Bearer " + token} if token else {}
        headers["User-Agent"] = "AniHeat-Health/1.0"
        with urlopen(Request(base + path, headers=headers), timeout=15) as response:
            if response.status != 200:
                raise RuntimeError(f"{path} HTTP {response.status}")
            body = response.read()
            if response.headers.get_content_type() == "application/json":
                return json.loads(body)
            return body

    index = fetch("/").decode()
    assets = re.findall(r'(?:src|href)="(/assets/[^"]+)"', index)
    if not assets or not all(fetch(asset) for asset in assets):
        raise RuntimeError("前端资源缺失")
    meta = fetch("/api/meta")
    if meta.get("appVersion") != APP_VERSION:
        raise RuntimeError("服务版本与当前代码不同")
    if meta["modelVersion"] != meta["model"].get("file") or not meta["stats"]["modelCount"]:
        raise RuntimeError("模型快照与权重不一致")
    stage = fetch("/api/aura/stage?period=weekly")
    if not all(stage["top15"].get(k) for k in ("anime", "male", "female")):
        raise RuntimeError("首页三榜不完整")
    for kind in ("anime", "male", "female"):
        board = fetch(f"/api/heat/board?season={stage['season']}&period={stage['period']}&type={kind}")
        if board["boardId"] != stage["boardId"] or len(board["rows"]) != stage["counts"][kind]:
            raise RuntimeError("榜单版本或条数不一致")
        cover = next(r["coverUrl"] for r in stage["top15"][kind] if r.get("coverUrl"))
        if not cover.endswith("?preview=1") or not fetch(cover):
            raise RuntimeError("小图缺失")
    item = next(i for i in fetch("/api/curve/list?limit=10")["items"] if i.get("bgmId"))
    bid = item["bgmId"]
    if not fetch(f"/api/curve/detail?bgm_id={bid}")["series"]["day"]:
        raise RuntimeError("曲线未就绪")
    if not fetch(f"/api/anime/{bid}?include=series")["series"]:
        raise RuntimeError("档案与曲线版本不一致")
    try:
        fetch("/api/admin/session")
    except HTTPError as err:
        if preview and err.code == 503 and json.load(err).get("code") == "admin_disabled":
            print("本地预览未配置管理员口令")
        elif err.code != 401:
            raise
    else:
        raise RuntimeError("匿名访问后台未被拒绝")
    if admin:
        if not re.fullmatch(r"http://127[.]0[.]0[.]1:[0-9]+", base):
            raise ValueError("管理验证仅允许本机")
        token = Path("admin.env").read_text().strip().split("=", 1)[1]
        if not fetch("/api/admin/session", token=token).get("admin"):
            raise RuntimeError("管理口令无效")
        if "visitors" not in fetch("/api/admin/traffic", token=token)["total"]:
            raise RuntimeError("访问统计不可用")
    print(base, meta["stats"], stage["season"], stage["period"], stage["capturedAt"])


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--url", default="http://127.0.0.1:8765")
    parser.add_argument("--admin", action="store_true")
    parser.add_argument("--preview", action="store_true", help="允许本地预览未配置管理口令")
    parser.add_argument("--wait", type=int, default=0)
    args = parser.parse_args()
    until = time.monotonic() + args.wait
    while True:
        try:
            check(args.url.rstrip("/"), admin=args.admin, preview=args.preview)
            return
        except (OSError, RuntimeError) as exc:
            if time.monotonic() >= until:
                raise
            print(str(exc)[:160], "等待服务就绪", flush=True)
            time.sleep(2)


if __name__ == "__main__":
    main()
