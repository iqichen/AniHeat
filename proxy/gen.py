"""订阅 → mihomo 配置 + 节点表；订阅刷新用蓝绿两套 mihomo 无缝切换。

  python proxy/gen.py --refresh  # 定时任务：拉订阅 → 在“另一套”mihomo 上起新配置 → 健康检查 + 巡检
                                 #  → 原子换 nodes.json（AniHeat 30 秒内热加载）→ 等在途请求走完 → 停旧的一套
  python proxy/gen.py --probe    # 只巡检当前这套：每个节点一个 B站轻请求，记出口 IP，不通的 enabled=false
  python proxy/gen.py --status   # 看当前是哪套、多少节点

蓝绿：blue 端口 8000 起、控制口 9101；green 端口 8500 起、控制口 9102。systemd 单元 mihomo@blue / mihomo@green。
任何一步失败：停掉新起的那套，旧的继续用，nodes.json 不动。订阅地址不打印。
拉订阅先试主订阅（sub_url）；拉失败或没有可用节点则改用备用（sub_url_backup）。
主订阅巡检全部不通时，再改用备用重试一次。日志只写用了主还是备。
机密：sub_url、sub_url_backup、sub.yaml、mihomo-*.yaml（含节点密码）——不进 git、不进打包，chmod 600。
"""
from __future__ import annotations

import concurrent.futures
from http.client import HTTPSConnection
import json
import os
import re
import socket
import subprocess
import sys
import time
import urllib.request

import yaml

HERE = os.path.dirname(os.path.abspath(__file__))
SUB_URL = os.path.join(HERE, "sub_url")
SUB_URL_BACKUP = os.path.join(HERE, "sub_url_backup")
SUB_YAML = os.path.join(HERE, "sub.yaml")
NODES_JSON = os.path.join(HERE, "nodes.json")
MIHOMO = os.environ.get("MIHOMO_BIN", "/usr/local/bin/mihomo")
COLORS = {"blue": (8000, "127.0.0.1:9101"), "green": (8500, "127.0.0.1:9102")}
DRAIN_SEC = 90          # 换表后旧那套再留多久：AniHeat 30 秒内换表 + 在途请求最长 15 秒，留足余量
SKIP = re.compile(r"剩余流量|套餐到期|跑不起来|官网|过期|过滤掉")
REGIONS = [("香港", "HK"), ("台湾", "TW"), ("日本", "JP"), ("韩国", "KR"), ("新加坡", "SG"), ("越南", "VN"),
           ("泰国", "TH"), ("菲律宾", "PH"), ("美国", "US"), ("英国", "UK")]


def conf_path(color: str) -> str:
    return os.path.join(HERE, f"mihomo-{color}.yaml")


def _secret_write(path: str, text: str) -> None:
    old = os.umask(0o077)
    try:
        with open(path + ".tmp", "w", encoding="utf-8") as f:
            f.write(text)
        os.replace(path + ".tmp", path)
        os.chmod(path, 0o600)
    finally:
        os.umask(old)


def _read_nodes() -> dict:
    try:
        with open(NODES_JSON, encoding="utf-8") as f:
            data = json.load(f)
    except (OSError, ValueError):
        return {"color": "", "nodes": []}
    return data if isinstance(data, dict) else {"color": "", "nodes": data}


def _write_nodes(color: str, nodes: list[dict]) -> None:
    """原子替换：AniHeat 节点池按修改时间热加载，不会读到半个文件。"""
    with open(NODES_JSON + ".tmp", "w", encoding="utf-8") as f:
        json.dump({"color": color, "updated": time.strftime("%Y-%m-%dT%H:%M:%S"), "nodes": nodes},
                  f, ensure_ascii=False, indent=1)
    os.replace(NODES_JSON + ".tmp", NODES_JSON)


def _proxies_from(sub: dict | None) -> list[dict]:
    if not isinstance(sub, dict):
        return []
    return [p for p in sub.get("proxies") or [] if p.get("server") and not SKIP.search(str(p.get("name", "")))]


def _fetch_body(path: str) -> str:
    with open(path, encoding="utf-8") as f:
        url = f.read().strip()
    req = urllib.request.Request(url, headers={"User-Agent": "clash.meta"})
    try:
        with urllib.request.urlopen(req, timeout=40) as resp:
            body = resp.read().decode("utf-8")
    except Exception as exc:  # noqa: BLE001  异常文本可能带订阅地址，只报类型
        raise RuntimeError(f"拉失败（{type(exc).__name__}）") from None
    if "proxies:" not in body:
        raise RuntimeError("不是 Clash 配置")
    if not _proxies_from(yaml.safe_load(body)):
        raise RuntimeError("没有可用节点")
    return body


def fetch(*, source: str = "auto") -> str:
    """拉订阅写入 sub.yaml。返回实际用的是 main 还是 backup。地址不打印。"""
    def use(path: str, label: str) -> str:
        body = _fetch_body(path)
        _secret_write(SUB_YAML, body)
        print(f"已用{'主' if label == 'main' else '备用'}订阅", flush=True)
        return label

    if source == "backup":
        if not os.path.exists(SUB_URL_BACKUP):
            raise SystemExit("备用订阅文件不存在，保留旧配置")
        try:
            return use(SUB_URL_BACKUP, "backup")
        except RuntimeError as exc:
            raise SystemExit(f"拉备用订阅失败（{exc}），保留旧配置") from None

    try:
        return use(SUB_URL, "main")
    except RuntimeError as exc:
        if not os.path.exists(SUB_URL_BACKUP):
            raise SystemExit(f"拉主订阅失败（{exc}），没有备用，保留旧配置") from None
        try:
            body = _fetch_body(SUB_URL_BACKUP)
        except RuntimeError as exc2:
            raise SystemExit(f"主订阅不可用（{exc}），备用也失败（{exc2}），保留旧配置") from None
        _secret_write(SUB_YAML, body)
        print(f"主订阅不可用（{exc}），已改用备用订阅", flush=True)
        return "backup"


def region_of(name: str) -> str:
    return next((code for key, code in REGIONS if key in name), "OTHER")


def build(color: str) -> list[dict]:
    """给 color 这一套生成配置（mihomo -t 校验），返回节点表（未巡检）。"""
    base, controller = COLORS[color]
    with open(SUB_YAML, encoding="utf-8") as f:
        sub = yaml.safe_load(f)
    proxies = _proxies_from(sub)
    if not proxies:
        raise SystemExit("订阅里没有可用节点，保留旧配置")
    nodes, listeners = [], []
    for i, p in enumerate(proxies):
        nodes.append({"name": p["name"], "region": region_of(p["name"]), "port": base + i, "type": p.get("type", "")})
        listeners.append({"name": f"n{i}", "type": "mixed", "listen": "127.0.0.1", "port": base + i,
                          "proxy": p["name"], "udp": False})
    cfg = {"mode": "rule", "log-level": "warning", "allow-lan": False, "bind-address": "127.0.0.1", "ipv6": False,
           "external-controller": controller, "profile": {"store-selected": False},
           "proxies": proxies, "listeners": listeners, "rules": ["MATCH,DIRECT"]}
    path = conf_path(color)
    _secret_write(path + ".new", yaml.safe_dump(cfg, allow_unicode=True, sort_keys=False))
    if subprocess.run([MIHOMO, "-t", "-d", HERE, "-f", path + ".new"], capture_output=True).returncode != 0:
        os.remove(path + ".new")
        raise SystemExit("新配置没通过 mihomo -t，保留旧配置")
    os.replace(path + ".new", path)
    return nodes


def _systemctl(*args: str) -> bool:
    return subprocess.run(["sudo", "systemctl", *args], capture_output=True).returncode == 0


def _healthy(color: str, nodes: list[dict], timeout: float = 40) -> bool:
    """控制口能答、全部节点端口都在听。"""
    _, controller = COLORS[color]
    deadline = time.time() + timeout
    while time.time() < deadline:
        try:
            urllib.request.urlopen(f"http://{controller}/version", timeout=3).read()
            for n in nodes:
                socket.create_connection(("127.0.0.1", n["port"]), timeout=2).close()
            return True
        except OSError:
            time.sleep(1)
    return False


def probe_nodes(nodes: list[dict]) -> list[dict]:
    """每个节点一个很轻的 B站请求（/x/web-interface/zone），记出口 IP；不通的 enabled=false。"""
    def one(n: dict) -> None:
        # Explicit CONNECT also keeps the probe proxied when NO_PROXY is set.
        conn = HTTPSConnection("127.0.0.1", n["port"], timeout=12)
        conn.set_tunnel("api.bilibili.com", 443)
        try:
            conn.request("GET", "/x/web-interface/zone", headers={"User-Agent": "Mozilla/5.0"})
            with conn.getresponse() as resp:
                n["exit"] = json.loads(resp.read().decode("utf-8"))["data"]["addr"]
                n["enabled"] = True
        except Exception:   # noqa: BLE001
            n["exit"], n["enabled"] = "", False
        finally:
            conn.close()

    with concurrent.futures.ThreadPoolExecutor(8) as ex:
        list(ex.map(one, nodes))
    return nodes


def _summary(nodes: list[dict]) -> str:
    good = [n for n in nodes if n.get("enabled")]
    return f"可用 {len(good)}/{len(nodes)} 个节点，出口 IP {len({n['exit'] for n in good})} 个"


def _bring_up(color: str, nodes: list[dict]) -> None:
    """起一套并巡检。健康检查失败直接退出；节点全不通抛 NodesDown。调用方负责停这套。"""
    _systemctl("restart", f"mihomo@{color}")
    if not _healthy(color, nodes):
        raise SystemExit(f"新的一套（{color}）没起来，保留旧的")
    probe_nodes(nodes)
    if not any(n.get("enabled") for n in nodes):
        raise NodesDown


class NodesDown(Exception):
    """这一套节点巡检全部不通。"""


def refresh() -> None:
    cur = _read_nodes().get("color") or ""
    new = "green" if cur == "blue" else "blue"
    source = fetch()
    nodes = build(new)
    try:
        try:
            _bring_up(new, nodes)
        except NodesDown:
            if source != "main" or not os.path.exists(SUB_URL_BACKUP):
                raise SystemExit("新的一套节点全部不通，保留旧的") from None
            _systemctl("stop", f"mihomo@{new}")
            print("主订阅节点全部不通，改试备用订阅", flush=True)
            fetch(source="backup")
            nodes = build(new)
            try:
                _bring_up(new, nodes)
            except NodesDown:
                raise SystemExit("主、备订阅节点全部不通，保留旧的") from None
    except BaseException:
        _systemctl("stop", f"mihomo@{new}")
        raise
    _systemctl("enable", f"mihomo@{new}")
    _write_nodes(new, nodes)          # AniHeat 30 秒内换到新端口
    print(f"已切到 {new}：{_summary(nodes)}", flush=True)
    if cur in COLORS:
        time.sleep(DRAIN_SEC)          # 旧端口上的在途请求走完
        _systemctl("disable", "--now", f"mihomo@{cur}")
        print(f"旧的一套（{cur}）已停", flush=True)


def probe_current() -> None:
    data = _read_nodes()
    nodes = probe_nodes(data["nodes"])
    _write_nodes(data.get("color") or "", nodes)
    print(_summary(nodes))


if __name__ == "__main__":
    if "--refresh" in sys.argv:
        refresh()
    elif "--probe" in sys.argv:
        probe_current()
    else:
        d = _read_nodes()
        print(f"当前 {d.get('color') or '-'}，{_summary(d['nodes'])}")
