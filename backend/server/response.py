"""HTTP 响应（JSON、gzip）和对用户友好的错误文案。
"""
from __future__ import annotations


# ===== response：接口响应和 gzip。
import gzip
import json
import threading
from dataclasses import dataclass, field

JSON_TYPE = "application/json; charset=utf-8"
GZIP_MIN_BYTES = 1024
_COMPRESSIBLE = ("application/json", "text/")


@dataclass
class Response:
    code: int
    body: bytes
    content_type: str = JSON_TYPE
    cache: str = "no-store"
    headers: dict[str, str] = field(default_factory=dict)


def json_response(code: int, payload) -> Response:
    return Response(code, json.dumps(payload, ensure_ascii=False).encode("utf-8"))


def wants_gzip(accept_encoding: str | None) -> bool:
    for part in (accept_encoding or "").split(","):
        token, _, params = part.strip().partition(";")
        if token.strip().lower() in ("gzip", "*"):
            q = params.strip().lower()
            return not (q.startswith("q=") and q[2:].strip() in ("0", "0.0", "0.00", "0.000"))
    return False


class _GzipMemo:
    """同一个 bytes 对象（例如续作曲线列表，重算前一直是同一份）只压一次。"""

    def __init__(self) -> None:
        self._mu = threading.Lock()
        self._src: bytes | None = None
        self._gz = b""

    def compress(self, body: bytes) -> bytes:
        with self._mu:
            if self._src is body:
                return self._gz
        gz = gzip.compress(body, compresslevel=6, mtime=0)
        if len(body) >= 64 * 1024:      # 只记大块
            with self._mu:
                self._src, self._gz = body, gz
        return gz


_memo = _GzipMemo()


def maybe_gzip(resp: Response, accept_encoding: str | None) -> tuple[bytes, bool]:
    """返回 (要发的字节, 是否 gzip)。只压 JSON / 文本，且大于 GZIP_MIN_BYTES。"""
    if len(resp.body) <= GZIP_MIN_BYTES or not resp.content_type.startswith(_COMPRESSIBLE):
        return resp.body, False
    if not wants_gzip(accept_encoding):
        return resp.body, False
    return _memo.compress(resp.body), True


# ===== errors：接口错误类型和给网页看的错误文案。
class Cooling(Exception):
    """两轮排行之间的冷却（429）。"""


WIND_DIALOG = "B站风控，请过10分钟再试"


def friendly_error(err: str) -> str:
    dialogs = (
        ("BILI_API_BLOCKED", "B站风控拦截了搜索，请稍后再试。"),
        ("BILI_API_TIMEOUT", "连接 B站超时。请检查网络或代理后再试。"),
        ("BILI_API_OFFLINE", "请求没有送到 B站。请检查网络、代理或证书。"),
        ("BILI_API_REJECTED", "B站接口返回了错误。请稍后再试。"),
        ("BILI_API_FAILED", "搜索没有完成。"),
    )
    for prefix, body in dialogs:
        if prefix not in err:
            continue
        detail = err.replace(prefix, "", 1).strip()
        return body + (f"\n{detail}" if detail else "")
    return err or "计算没有完成。"
