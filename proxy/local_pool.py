"""python -m proxy.local_pool 不带参数时前台托管，Ctrl+C 或 --stop 结束。"""
from __future__ import annotations

import argparse
import hashlib
import json
import os
from pathlib import Path
import re
import shutil
import signal
import socket
import subprocess
import tempfile
import time
import urllib.request

import yaml

if __package__:
    from .gen import probe_nodes, region_of
else:
    from gen import probe_nodes, region_of


ROOT = Path(__file__).resolve().parent
CONFIG = ROOT / "mihomo-blue.yaml"
TABLE = ROOT / "nodes.json"
CONTROL = "127.0.0.1:9101"
MARKER = Path(tempfile.gettempdir()) / ("aniheat-" + hashlib.sha256(os.fsencode(ROOT)).hexdigest()[:16])
SKIP = re.compile("剩余流量|套餐到期|跑不起来|官网|过期|过滤掉|重置|流量|到期|网址|群组|公告|节点不通|更新订阅")


def find_mihomo() -> str:
    for candidate in (os.getenv("MIHOMO_BIN"), r"D:\Utilities\Clash Verge\verge-mihomo.exe", "mihomo"):
        if candidate and (binary := shutil.which(candidate)):
            return binary
    raise RuntimeError("找不到 mihomo，请设置 MIHOMO_BIN")


def merge_proxies(*subscriptions) -> list[dict]:
    """忽略显示名去重，同名不同配置则保留并改名。"""
    result, seen, names = [], set(), set()
    for sub in subscriptions:
        if not isinstance(sub, dict):
            continue
        for item in sub.get("proxies") or ():
            if not isinstance(item, dict) or not item.get("server"):
                continue
            name = str(item.get("name") or "").strip()
            if not name or SKIP.search(name):
                continue
            key = yaml.safe_dump({k: v for k, v in item.items() if k != "name"}, sort_keys=True)
            if key in seen:
                continue
            seen.add(key)
            label, suffix = name, 2
            while label in names:
                label = f"{name} ({suffix})"
                suffix += 1
            names.add(label)
            result.append(dict(item, name=label))
    return result


def _fetch(filename: str) -> dict:
    fallback = "http://127.0.0.1:7897"
    for routes in ({}, {"http": fallback, "https": fallback}):
        try:
            url = (ROOT / filename).read_text(encoding="utf-8-sig").strip()
            if not url.startswith(("https://", "http://")):
                break
            req = urllib.request.Request(url, headers={"User-Agent": "clash.meta"})
            opener = urllib.request.build_opener(urllib.request.ProxyHandler(routes))
            with opener.open(req, timeout=30) as response:
                sub = yaml.safe_load(response.read())
            if merge_proxies(sub):
                return sub
        except Exception:
            # URL、响应内容和 YAML 异常都可能包含机密。
            continue
    print(f"{filename} 不可用")
    return {}


def _alive() -> bool:
    opener = urllib.request.build_opener(urllib.request.ProxyHandler({}))
    try:
        with opener.open(f"http://{CONTROL}/version", timeout=1) as response:
            return bool(json.load(response).get("version"))
    except (OSError, ValueError, AttributeError):
        return False


def _wait_ready(process, nodes):
    deadline = time.monotonic() + 40
    pending = [n["port"] for n in nodes]
    while process.poll() is None and time.monotonic() < deadline:
        if _alive():
            try:
                while pending:
                    with socket.create_connection(("127.0.0.1", pending[-1]), timeout=0.25):
                        pending.pop()
                return
            except OSError:
                pass
        time.sleep(0.25)
    raise RuntimeError("mihomo 启动失败或超时")


def _write(path: Path, content: str, binary: str | None = None):
    stream = tempfile.NamedTemporaryFile(dir=ROOT, delete=False, suffix=path.suffix,
                                         mode="w", encoding="utf-8")
    temp = Path(stream.name)
    try:
        with stream:
            stream.write(content)
        if binary:
            check = subprocess.run([binary, "-t", "-d", ROOT, "-f", temp],
                                   capture_output=True, timeout=45)
            if check.returncode:
                raise RuntimeError("mihomo -t 校验失败，保留原配置")
        os.replace(temp, path)
    finally:
        temp.unlink(missing_ok=True)


def _configure(binary: str) -> None:
    proxies = merge_proxies(_fetch("sub_url"), _fetch("sub_url_backup"))
    if not proxies:
        raise RuntimeError("两份订阅均无可用节点")
    listeners = [dict(name=f"n{i}", type="mixed", listen="127.0.0.1", port=8000+i,
                      proxy=p["name"], udp=False) for i, p in enumerate(proxies)]
    cfg = {"mode": "direct", "allow-lan": False, "bind-address": "127.0.0.1",
           "external-controller": CONTROL, "log-level": "warning", "ipv6": False,
           "proxies": proxies, "listeners": listeners}
    _write(CONFIG, yaml.safe_dump(cfg, allow_unicode=True, sort_keys=False), binary)


def _configured_nodes() -> list[dict]:
    try:
        cfg = yaml.safe_load(CONFIG.read_bytes())
        types = {p["name"]: p.get("type", "") for p in cfg["proxies"]}
        nodes = [dict(name=n["proxy"], region=region_of(n["proxy"]), port=n["port"],
                      type=types[n["proxy"]]) for n in cfg["listeners"]]
        if nodes and cfg["external-controller"] == CONTROL:
            return nodes
    except (yaml.YAMLError, KeyError, TypeError, ValueError):
        pass
    raise RuntimeError("本地配置无效，请使用 --refresh")


def _cached() -> list[dict]:
    if not TABLE.exists():
        return []
    data = json.loads(TABLE.read_text(encoding="utf-8"))
    if isinstance(data, list):
        return data
    return data.get("nodes", []) if data.get("color", "blue") == "blue" else []


def _summary(nodes):
    good = [n for n in nodes if n.get("enabled")]
    return f"可用 {len(good)}/{len(nodes)}，出口 IP {len({n.get('exit') for n in good})}"


class LocalProxyPool:
    def __init__(self, *, refresh=False):
        self.refresh = refresh
        self.process = None
        self.nodes = []

    def __enter__(self):
        try:
            running = _alive()
            if running and self.refresh:
                raise RuntimeError("9101 已有实例，请先停止该实例再刷新")
            if running:
                self.nodes = _cached()
                if not self.nodes:
                    raise RuntimeError("9101 已有实例但缺少对应的 blue 节点表")
            else:
                binary = find_mihomo()
                if self.refresh or not CONFIG.exists():
                    _configure(binary)
                self.nodes = _configured_nodes()
                self.process = subprocess.Popen(
                    [binary, "-d", ROOT, "-f", CONFIG], stdout=subprocess.DEVNULL,
                    stderr=subprocess.DEVNULL, start_new_session=os.name != "nt",
                    creationflags=subprocess.CREATE_NEW_PROCESS_GROUP if os.name == "nt" else 0)
                _wait_ready(self.process, self.nodes)
            probe_nodes(self.nodes)
            failed = [n for n in self.nodes if not n.get("exit")]
            if len(failed) * 2 > len(self.nodes):
                time.sleep(2.0)
                probe_nodes(failed)
            if not any(n.get("exit") for n in self.nodes):
                raise RuntimeError("所有节点均不可用")
            for node in self.nodes:
                node["enabled"] = bool(node.get("exit"))
            data = dict(color="blue", updated=time.strftime("%Y-%m-%dT%H:%M:%S"), nodes=self.nodes)
            _write(TABLE, json.dumps(data, ensure_ascii=False, indent=1))
            print(_summary(self.nodes), flush=True)
            return self
        except BaseException:
            self.close()
            raise

    def close(self):
        child, self.process = self.process, None
        if child is None or child.poll() is not None:
            return
        try:
            child.send_signal(signal.CTRL_BREAK_EVENT if os.name == "nt" else signal.SIGTERM)
            child.wait(timeout=8)
        except (OSError, subprocess.TimeoutExpired):
            child.kill()
            child.wait()

    def __exit__(self, *args):
        self.close()


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    group = parser.add_mutually_exclusive_group()
    group.add_argument("--refresh", action="store_true", help="重新生成配置并巡检一次")
    group.add_argument("--probe", action="store_true", help="巡检一次")
    group.add_argument("--status", action="store_true", help="查看控制口与上次巡检结果")
    group.add_argument("--stop", action="store_true", help="通知本目录的前台管理器退出")
    args = parser.parse_args()
    if args.status:
        print("9101 在线" if _alive() else "9101 离线", _summary(_cached()))
    elif args.stop:
        if MARKER.exists():
            MARKER.unlink()
            print("已请求前台管理器停止")
        else:
            print("没有前台管理器")
    else:
        with LocalProxyPool(refresh=args.refresh) as pool:
            if args.refresh or args.probe or pool.process is None:
                return
            # 只通知本管理器，不根据端口或历史 PID 杀进程。
            MARKER.touch()
            try:
                while MARKER.exists() and pool.process.poll() is None:
                    time.sleep(0.5)
            finally:
                MARKER.unlink(missing_ok=True)


if __name__ == "__main__":
    try:
        main()
    except KeyboardInterrupt:
        pass
    except (RuntimeError, OSError, subprocess.TimeoutExpired) as exc:
        raise SystemExit(str(exc)) from None
