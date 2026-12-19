"""Run an ephemeral local preview check, then shut it down."""
from pathlib import Path
import os
import socket
import threading
import time
import sys
import uvicorn


def main():
    cache = Path(__file__).resolve().parents[1] / "cache/preview"
    cache.mkdir(exist_ok=True, parents=True)
    os.environ.update(ANIHEAT_WEB_DB=str(cache / "web.db"), ANIHEAT_TRAFFIC_DB=str(cache / "traffic.db"))
    os.environ.pop("ANIHEAT_ADMIN_TOKEN", None)
    from backend.web.app import create_app
    from scripts.check import check

    with socket.socket() as listener:
        listener.bind(("127.0.0.1", 0))
        server = uvicorn.Server(uvicorn.Config(create_app(enable_background=False), log_level="warning"))
        thread = threading.Thread(target=server.run, kwargs={"sockets": [listener]}, daemon=True)
        thread.start()
        try:
            until = time.monotonic() + 10
            while not server.started and thread.is_alive() and time.monotonic() < until:
                time.sleep(.05)
            if not server.started:
                raise RuntimeError("预览启动失败")
            check(f"http://127.0.0.1:{listener.getsockname()[1]}", preview=True)
            assert not any(m.partition(".")[0] == "kizashi" for m in sys.modules)
        finally:
            server.should_exit = True
            thread.join(5)


if __name__ == "__main__":
    main()
