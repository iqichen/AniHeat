import json
import os
import secrets

from fastapi import Request

from .shared import ROOT, fail


def admin_token():
    token = os.getenv("ANIHEAT_ADMIN_TOKEN", "").strip()
    if token:
        return token
    try:
        data = json.loads((ROOT / "data/admins.json").read_text(encoding="utf-8-sig"))
    except (OSError, ValueError):
        return ""
    value = data.get("admin_token") if isinstance(data, dict) else None
    return value.strip() if isinstance(value, str) else ""


def require_admin(request: Request):
    expected = admin_token()
    if not expected:
        fail(503, "admin_disabled", "管理控制台未配置口令")
    scheme, _, value = request.headers.get("authorization", "").partition(" ")
    if ("token" in request.query_params or scheme.lower() != "bearer"
            or not secrets.compare_digest(value.encode(), expected.encode())):
        fail(401, "unauthorized", "管理口令无效", {"WWW-Authenticate": "Bearer"})
