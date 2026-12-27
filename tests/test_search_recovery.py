import asyncio
from unittest.mock import AsyncMock, Mock

import pytest

from backend.heat.client import BiliSearchClient
from backend.heat.models import SearchOutcome
from backend.lib import bili, node_pool


VIDEO = dict(bvid="BV123", title="星之旅", pubdate=12, play=200, duration="01:00")
PAGE = dict(result=[VIDEO], page="2", numPages=3)


@pytest.fixture
def transport(monkeypatch):
    pool = Mock()
    pool.acquire = AsyncMock(return_value=node_pool.Node("test", "http://127.0.0.1:8000"))
    api = AsyncMock()
    monkeypatch.setattr(node_pool, "pool", lambda: pool)
    monkeypatch.setattr(bili, "node_identity", AsyncMock(return_value=None))
    monkeypatch.setattr(bili, "bili_search_api", api)
    monkeypatch.setattr(bili, "rotate_after_packet", Mock())
    monkeypatch.setattr(bili, "close_sessions", AsyncMock())
    monkeypatch.setattr(asyncio, "sleep", AsyncMock())
    return pool, api


async def search():
    async with BiliSearchClient() as client:
        a, b = await asyncio.gather(*(client.search_videos(
            "星之旅", page=2, order="click", begin_s=10, end_s=50) for _ in range(2)))
        assert a is b
        return a


@pytest.mark.parametrize("exc,reason", [
    (TimeoutError("private-url"), "timeout"),
    (ConnectionResetError("private-url"), "offline"),
    (ConnectionRefusedError("private-url"), "local_proxy"),
])
def test_shared_page_recovers_once_without_leaking_transport_errors(transport, exc, reason):
    pool, api = transport
    api.side_effect = [exc, PAGE]
    result = asyncio.run(search())
    assert result.outcome == SearchOutcome.VIDEOS and result.retry_reason == reason
    assert api.await_count == pool.release.call_count == 2
    assert api.await_args_list[0] == api.await_args_list[1]
    assert "private-url" not in str(pool.release.call_args_list)
    assert pool.local_outage.call_count == int(reason == "local_proxy")
    assert pool.release.call_args_list[0].kwargs["count"] == (reason != "local_proxy")


def test_persistent_timeout_stops_after_one_retry(transport):
    pool, api = transport
    api.side_effect = TimeoutError()
    result = asyncio.run(search())
    assert result.reason == result.retry_reason == "timeout"
    assert result.outcome == SearchOutcome.ERROR and pool.release.call_count == 2


def test_http_response_is_not_retried_even_if_message_mentions_timeout(transport):
    _, api = transport
    exc = RuntimeError("rate limit timeout")
    exc.status = 429
    api.side_effect = exc
    assert asyncio.run(search()).reason == "api"
    assert api.await_count == 1


def test_valid_items_survive_a_mixed_response(transport):
    _, api = transport
    api.return_value = dict(PAGE, result=[None, {}, {"bvid": "bad"}, VIDEO])
    result = asyncio.run(search())
    assert result.outcome == SearchOutcome.VIDEOS and result.videos[-1]["bvid"] == "BV123"
    assert result.num_pages == 3 and api.await_count == 1


@pytest.mark.parametrize("response,outcome,reason", [
    (dict(numResults=0, numPages=0), "empty", ""),
    (dict(numResults=5, numPages=1), "empty", ""),
    (dict(numResults=5, numPages=0), "error", "invalid_page"),
    (dict(PAGE, page=1), "error", "invalid_page"),
    (dict(result=[{"bvid": "BV123"}]), "error", "invalid_rows"),
    (dict(v_voucher="challenge"), "packet", "voucher"),
    (RuntimeError("412"), "error", "blocked"),
    (RuntimeError("csrf"), "banned", "csrf"),
])
def test_other_outcomes_do_not_retry(transport, response, outcome, reason):
    pool, api = transport
    api.side_effect = [response]
    result = asyncio.run(search())
    assert (result.outcome.value, result.reason, result.retry_reason) == (outcome, reason, "")
    assert api.await_count == pool.release.call_count == 1
    if reason.startswith("invalid"):
        assert not pool.release.call_args.kwargs["count"]
