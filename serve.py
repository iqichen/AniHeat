"""AniHeat 单进程后端，同时托管 frontend/dist。"""
import argparse
import os
from pathlib import Path

import uvicorn

def main(argv=None):
    parser = argparse.ArgumentParser(description="AniHeat")
    parser.add_argument("--host", default=os.getenv("ANIHEAT_HOST") or "127.0.0.1")
    parser.add_argument("--port", type=int, default=os.getenv("ANIHEAT_PORT") or "8765")
    parser.add_argument("--preview", action="store_true", help="读取已发布的本地续作曲线，关闭定时采集和自动刷新")
    args = parser.parse_args(argv)
    if args.preview:
        # Resolve these before importing the app. The production process reads paths at import time.
        root = Path(__file__).resolve().parent
        data = root / "data"
        from anidb import CATALOG
        if not CATALOG.is_file():
            parser.error("缺少 AniDB 资料库")
        for name, path in {
            "ANIME_DB": CATALOG,
            "SETTLED_JSON": data / "settled.json",
            "TUNING_JSON": data / "tuning.json",
            "WEB_DB": root / "cache/preview/web.db",
            "TRAFFIC_DB": root / "cache/preview/traffic.db",
        }.items():
            os.environ["ANIHEAT_" + name] = str(path)
        (root / "cache/preview").mkdir(parents=True, exist_ok=True)
        os.environ.pop("ANIHEAT_ADMIN_TOKEN", None)
        args.host = "127.0.0.1"
    from backend.web.app import create_app
    if args.preview:
        from backend.heat import init_v2_schema
        init_v2_schema()
    uvicorn.run(create_app(enable_background=not args.preview), host=args.host, port=args.port, workers=1)


if __name__ == "__main__":
    main()
