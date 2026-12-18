"""Thread-safe, burst-one scheduling and durable JSON responses."""
from __future__ import annotations

import base64
import json
import math
import os
import re
import socket
import tempfile
import threading
import time
from dataclasses import dataclass
from email.utils import parsedate_to_datetime
from http.client import HTTPException
from pathlib import Path
from urllib.error import HTTPError
from urllib.parse import unquote, urlsplit
from urllib.request import HTTPRedirectHandler, ProxyHandler, Request, build_opener

from backend.version import USER_AGENT
from backend.lib import db, timeutil


@dataclass
class _Node:
    proxy: str | None
    ready: float = 0
    failures: int = 0
    busy: bool = False


def _local_proxies(path):
    try:
        nodes = json.loads(Path(path).read_text(encoding="utf-8-sig"))["nodes"]
    except (OSError, ValueError, KeyError, TypeError):
        return
    seen = set()
    for node in nodes:
        if not isinstance(node, dict) or node.get("enabled") is not True:
            continue
        # Unknown exits conservatively share a single slot.
        ip = str(node.get("exit") or "").strip()
        if ip in seen:
            continue
        try:
            port = int(node["port"])
            with socket.create_connection(("127.0.0.1", port), timeout=0.3):
                pass
        except (OSError, KeyError, ValueError, TypeError, OverflowError):
            continue
        seen.add(ip)
        yield f"http://127.0.0.1:{port}"


def _retry_after(value):
    if not value:
        return 0
    try:
        return max(0, int(value))
    except ValueError:
        try:
            return max(0, parsedate_to_datetime(value).timestamp() - timeutil.ts())
        except (ValueError, TypeError, OverflowError):
            return 0


class _NoRedirect(HTTPRedirectHandler):
    def redirect_request(self, req, fp, code, msg, headers, newurl):
        # A redirect would issue an unmetered request outside the selected tunnel.
        return None


def _request(url, body, headers, proxy):
    request = Request(url, data=body, headers=headers)
    if proxy:
        # Pin HTTPS CONNECT to the scheduled exit even if the host has
        # NO_PROXY or a Windows system proxy bypass list.
        parts = urlsplit(proxy if "://" in proxy else "http://" + proxy)
        if parts.scheme != "http" or not parts.hostname:
            raise ValueError("expected an HTTP CONNECT proxy (http://host:port)")
        if parts.username is not None:
            credentials = f"{unquote(parts.username)}:{unquote(parts.password or '')}"
            token = base64.b64encode(credentials.encode()).decode("ascii")
            request.add_unredirected_header("Proxy-Authorization", "Basic " + token)
        request.set_proxy(parts.netloc.rsplit("@", 1)[-1], "http")
    return request


@dataclass(frozen=True)
class Response:
    data: dict
    observed_at: str
    cached: bool = False


class ProxyHttpPool:
    def __init__(self, rate_per_node=1.0, proxy=None, *, nodes_path=None,
                 cache_dir=None, no_cache=False, timeout=20, retries=5):
        if not math.isfinite(rate_per_node) or rate_per_node <= 0 or retries < 0:
            raise ValueError("invalid rate or retries")
        self.interval = 1 / rate_per_node
        self.timeout = timeout
        self.retries = retries
        self.cache_dir = None if no_cache else Path(cache_dir or Path(db.CACHE_DIR) / "ingest")
        self.nodes = [_Node(p) for p in _local_proxies(nodes_path or Path(db.APP_DIR) / "proxy/nodes.json")]
        self.local = bool(self.nodes)
        if not self.local:
            fallback = proxy or os.getenv("HTTPS_PROXY") or os.getenv("HTTP_PROXY")
            if fallback:
                _request("https://localhost/", None, {}, fallback)
            self.nodes = [_Node(fallback)]
        self._condition = threading.Condition()
        self._cursor = 0
        self._locks = [threading.Lock() for _ in range(257)]

    def _acquire(self):
        # A bucket of capacity one refills at ready. Serialize each exit so
        # a pending 429 cannot be overtaken by another worker on that exit.
        with self._condition:
            while True:
                now = time.monotonic()
                delay = None
                for offset in range(len(self.nodes)):
                    index = (self._cursor + offset) % len(self.nodes)
                    node = self.nodes[index]
                    if node.busy:
                        continue
                    if node.ready <= now:
                        self._cursor = (index + 1) % len(self.nodes)
                        node.busy = True
                        node.ready = now + self.interval
                        return node
                    wait = node.ready - now
                    delay = wait if delay is None else min(delay, wait)
                self._condition.wait(delay)

    def _release(self, node, retry, after):
        with self._condition:
            if retry:
                node.failures = min(7, node.failures + 1)
                delay = max(after, 2 ** (node.failures - 1))
                node.ready = max(node.ready, time.monotonic() + delay)
            else:
                node.failures = 0
            node.busy = False
            self._condition.notify_all()

    def _path(self, source, key):
        if not all(re.fullmatch(r"[a-zA-Z0-9_-]+", str(s)) for s in (source, key)):
            raise ValueError("invalid cache path")
        return self.cache_dir / source / f"{key}.json"

    def lookup(self, source, key):
        if self.cache_dir is None:
            return None
        try:
            item = json.loads(self._path(source, key).read_text(encoding="utf-8"))
            if isinstance(item["data"], dict) and timeutil.parse(item["observed_at"]):
                return Response(item["data"], item["observed_at"], True)
        except (FileNotFoundError, ValueError, TypeError, KeyError, AttributeError):
            pass
        return None

    def save(self, source, key, result):
        if self.cache_dir is None:
            return
        path = self._path(source, key)
        path.parent.mkdir(parents=True, exist_ok=True)
        tmp = tempfile.NamedTemporaryFile(mode="w", encoding="utf-8", dir=path.parent, delete=False)
        try:
            with tmp:
                json.dump(dict(data=result.data, observed_at=result.observed_at), tmp, ensure_ascii=False)
            os.replace(tmp.name, path)
        finally:
            Path(tmp.name).unlink(missing_ok=True)

    def request_json(self, url, *, source, key, payload=None, validate=None):
        with self._locks[hash((source, str(key))) % len(self._locks)]:
            hit = self.lookup(source, key)
            if hit and (validate is None or validate(hit.data)):
                return hit
            result = self._fetch(url, payload, validate)
            self.save(source, key, result)
            return result

    def _fetch(self, url, payload, validate):
        body = None if payload is None else json.dumps(payload).encode()
        headers = {"User-Agent": USER_AGENT, "Accept": "application/json"}
        if body is not None:
            headers["Content-Type"] = "application/json"
        for attempt in range(self.retries + 1):
            node = self._acquire()
            retry, after = False, 0
            try:
                opener = build_opener(ProxyHandler({}), _NoRedirect())
                request = _request(url, body, headers, node.proxy)
                with opener.open(request, timeout=self.timeout) as res:
                    data = json.load(res)
                if not isinstance(data, dict) or (validate and not validate(data)):
                    raise ValueError(f"invalid API response: {str(data)[:240]}")
                return Response(data, timeutil.iso())
            except HTTPError as exc:
                exc.close()
                retry = exc.code == 429 or 500 <= exc.code < 600
                after = _retry_after(exc.headers.get("Retry-After")) if exc.headers else 0
                if not retry or attempt == self.retries:
                    raise
            except (OSError, HTTPException, ValueError):
                retry = True
                if attempt == self.retries:
                    raise
            finally:
                self._release(node, retry, after)
