"""AniHeat 单进程后端，同时托管 frontend/dist。"""
import argparse
import os

import uvicorn

from backend.web.app import create_app


def main(argv=None):
    parser = argparse.ArgumentParser(description="AniHeat")
    parser.add_argument("--host", default=os.getenv("ANIHEAT_HOST") or "127.0.0.1")
    parser.add_argument("--port", type=int, default=os.getenv("ANIHEAT_PORT") or "8765")
    args = parser.parse_args(argv)
    uvicorn.run(create_app(), host=args.host, port=args.port, workers=1)


if __name__ == "__main__":
    main()
