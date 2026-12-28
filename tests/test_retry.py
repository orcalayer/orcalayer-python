"""Offline tests for retry semantics (202 / 429 / 502) via httpx.MockTransport."""

import httpx
import pytest

from orcalayer import (
    APIError,
    AuthenticationError,
    OrcaLayer,
    RateLimitError,
    WalletComputingError,
    PremiumRequiredError,
)


def make_client(responses: list[httpx.Response]) -> OrcaLayer:
    """OrcaLayer whose HTTP layer replays canned responses in order."""
    queue = list(responses)

    def handler(request: httpx.Request) -> httpx.Response:
        return queue.pop(0)

    ol = OrcaLayer()
    ol._client = httpx.Client(transport=httpx.MockTransport(handler))
    return ol


def test_202_retries_once_then_returns_data():
    ol = make_client([
        httpx.Response(202, headers={"Retry-After": "1"}, json={"detail": "computing"}),
        httpx.Response(200, json={"wallet": "0xabc", "total_pnl": 1.0}),
    ])
    data = ol.wallet_overview("0xabc")
    assert data["total_pnl"] == 1.0


def test_202_twice_raises_computing_error():
    ol = make_client([
        httpx.Response(202, headers={"Retry-After": "1"}, json={"detail": "computing"}),
        httpx.Response(202, headers={"Retry-After": "30"}, json={"detail": "computing"}),
    ])
    with pytest.raises(WalletComputingError) as exc:
        ol.wallet_overview("0xabc")
    assert exc.value.retry_after == 30


def test_429_long_retry_after_raises_immediately():
    # Retry-After beyond 300s = daily quota; must not sleep/retry.
    ol = make_client([
        httpx.Response(429, headers={"Retry-After": "3600"}, json={"error": "daily"}),
    ])
    with pytest.raises(RateLimitError) as exc:
        ol.wallet_overview("0xabc")
    assert exc.value.retry_after == 3600


def test_429_short_then_ok_retries():
    ol = make_client([
        httpx.Response(429, headers={"Retry-After": "1"}, json={"error": "burst"}),
        httpx.Response(200, json={"ok": True}),
    ])
    assert ol.wallet_overview("0xabc") == {"ok": True}


def test_502_single_retry():
    ol = make_client([
        httpx.Response(502, text="bad gateway"),
        httpx.Response(200, json={"ok": True}),
    ])
    assert ol.markets(limit=1) == {"ok": True}


def test_429_then_502_then_ok():
    # The 502 retry budget is independent of the 429 budget.
    ol = make_client([
        httpx.Response(429, headers={"Retry-After": "1"}, json={"error": "burst"}),
        httpx.Response(502, text="bad gateway"),
        httpx.Response(200, json={"ok": True}),
    ])
    assert ol.markets(limit=1) == {"ok": True}


def test_unhandled_4xx_raises_api_error():
    ol = make_client([
        httpx.Response(404, json={"detail": "no such market"}),
    ])
    with pytest.raises(APIError) as exc:
        ol.markets(limit=1)
    assert exc.value.status_code == 404
    assert "no such market" in exc.value.body


@pytest.mark.parametrize("status, body, said", [
    (404, {"detail": "unknown city: atlantis"}, "OrcaLayer API: unknown city: atlantis (HTTP 404)"),
    (400, {"detail": {"error": "Per bet: from $1", "code": "bet"}}, "OrcaLayer API: Per bet: from $1 (HTTP 400)"),
    (404, {"error": "Endpoint not available in public API", "path": "x"}, "OrcaLayer API: Endpoint not available in public API (HTTP 404)"),
    (422, {"detail": [{"loc": ["query", "type"], "msg": "Field required"}, {"loc": ["query", "deadline"], "msg": "Field required"}]},
     "OrcaLayer API: type: Field required; deadline: Field required (HTTP 422)"),
    (418, {"weird": 1}, "Unexpected OrcaLayer API response (HTTP 418). Body: {"),
])
def test_the_error_says_what_the_server_said(status, body, said):
    with pytest.raises(APIError) as exc:
        make_client([httpx.Response(status, json=body)]).markets(limit=1)
    assert str(exc.value).startswith(said) and exc.value.body


def test_invalid_json_on_200_raises_api_error():
    ol = make_client([
        httpx.Response(200, text="<html>not json</html>"),
    ])
    with pytest.raises(APIError) as exc:
        ol.markets(limit=1)
    assert "not valid JSON" in str(exc.value)


def test_401_on_public_endpoint_mentions_anonymous():
    ol = make_client([
        httpx.Response(401, json={"error": "Invalid API key"}),
    ])
    with pytest.raises(AuthenticationError) as exc:
        ol.markets(limit=1)
    assert "without an API key" in str(exc.value)


def test_key_rejected_on_public_falls_back_to_anonymous():
    # A bad key 403s the Premium surface; the client retries once anonymously
    # on /api/v2 (no auth header) and returns the public data.
    seen: list[tuple[str, str | None]] = []

    def handler(request: httpx.Request) -> httpx.Response:
        seen.append((str(request.url), request.headers.get("Authorization")))
        if len(seen) == 1:
            return httpx.Response(403, json={"error": "not premium"})
        return httpx.Response(200, json={"ok": True})

    ol = OrcaLayer(api_key="bad-key")
    ol._client = httpx.Client(
        transport=httpx.MockTransport(handler),
        headers={"Authorization": "Bearer bad-key"},
    )
    assert ol.markets(limit=1) == {"ok": True}
    assert len(seen) == 2
    assert "/api/public/v1/" in seen[0][0] and seen[0][1] == "Bearer bad-key"
    assert "/api/v2/" in seen[1][0] and seen[1][1] is None


def test_premium_endpoint_403_does_not_fall_back():
    ol = make_client([httpx.Response(403, json={"error": "no premium plan"})])
    ol.api_key = "somekey"  # a keyed client hitting a Premium-only endpoint
    with pytest.raises(AuthenticationError) as exc:
        ol.whale_alerts(minutes=5)
    assert exc.value.status_code == 403


def test_retry_after_accepts_http_date():
    from datetime import datetime, timedelta, timezone
    from email.utils import format_datetime

    from orcalayer.client import _retry_after_seconds

    when = datetime.now(timezone.utc) + timedelta(seconds=30)
    resp = httpx.Response(429, headers={"Retry-After": format_datetime(when)})
    assert 20 <= _retry_after_seconds(resp) <= 31


def test_max_total_seconds_stops_retrying():
    # A retry that would sleep past the budget raises instead of blocking.
    ol = make_client([httpx.Response(429, headers={"Retry-After": "10"}, json={"error": "burst"})])
    ol.max_total_seconds = 1.0
    with pytest.raises(RateLimitError) as exc:
        ol.markets(limit=1)
    assert exc.value.retry_after == 10


def test_public_fallback_is_sticky():
    # After a key is rejected once on a public endpoint, later public calls skip
    # auth (a single anonymous request) instead of re-hitting the premium surface.
    seen: list[tuple[str, str | None]] = []

    def handler(request: httpx.Request) -> httpx.Response:
        seen.append((str(request.url), request.headers.get("Authorization")))
        if "/api/public/v1/" in str(request.url):
            return httpx.Response(403, json={"error": "not premium"})
        return httpx.Response(200, json={"ok": True})

    ol = OrcaLayer(api_key="bad-key")
    ol._client = httpx.Client(
        transport=httpx.MockTransport(handler),
        headers={"Authorization": "Bearer bad-key"},
    )
    ol.markets(limit=1)      # premium 403 -> falls back to public (2 requests)
    ol.leaderboard(limit=1)  # sticky: straight to public, no second premium hit
    assert len(seen) == 3
    assert "/api/v2/" in seen[2][0] and seen[2][1] is None


def test_backtest_batch_body_and_no_retry():
    import json
    seen = []

    def handler(request: httpx.Request) -> httpx.Response:
        seen.append(request)
        return httpx.Response(200, json={"results": []}) if len(seen) == 1 else httpx.Response(429, headers={"Retry-After": "5"}, json={"error": "Not enough requests left"})

    ol = OrcaLayer(api_key="sk_orca_TESTONLY")
    ol._client = httpx.Client(transport=httpx.MockTransport(handler), headers={"Authorization": "Bearer sk_orca_TESTONLY"}, timeout=30.0)
    ol.backtest_batch(["0xa", "0xb"], since="2026-06-01", stake_usd=25)
    assert (seen[0].method, seen[0].url.path) == ("POST", "/api/public/v1/whales/backtest/batch")
    assert json.loads(seen[0].content) == {"addresses": ["0xa", "0xb"], "since": "2026-06-01", "stake_usd": 25, "slippage_cents": 1, "include_positions": False, "positions_limit": 100}
    assert seen[0].extensions["timeout"]["read"] == 90.0
    with pytest.raises(RateLimitError):
        ol.backtest_batch(["0xa"])
    assert len(seen) == 2


def test_smart_history_body_and_key():
    import datetime
    import json
    seen = []

    def handler(request: httpx.Request) -> httpx.Response:
        seen.append((request.url.path, json.loads(request.content)))
        return httpx.Response(200, json={"wallets": []}) if len(seen) < 4 else httpx.Response(400, json={"error": "date: a day as YYYY-MM-DD"})

    ol = OrcaLayer(api_key="sk_orca_TESTONLY")
    ol._client = httpx.Client(transport=httpx.MockTransport(handler), timeout=30.0)
    ol.smart_history(["0xa"])
    ol.smart_history(("0xa", "0xb"), "2026-11-01")
    ol.smart_history(["0xa"], datetime.date(2026, 11, 1))
    assert {p for p, _ in seen} == {"/api/public/v1/wallets/smart-history"}
    assert [b for _, b in seen] == [{"wallets": ["0xa"]}, {"wallets": ["0xa", "0xb"], "date": "2026-11-01"}, {"wallets": ["0xa"], "date": "2026-11-01"}]
    with pytest.raises(APIError) as e:
        ol.smart_history(["0xa"], "01.11.2026")
    assert e.value.status_code == 400 and len(seen) == 4
    with pytest.raises(PremiumRequiredError):
        OrcaLayer(api_key="").smart_history(["0xa"])


def test_wallet_changes_body_cursor_and_no_retry():
    import json
    seen = []

    def handler(request: httpx.Request) -> httpx.Response:
        seen.append(json.loads(request.content))
        return httpx.Response(200, json={"cursor": "c2"}) if len(seen) < 3 else httpx.Response(410, json={"error": "old", "code": "cursor_expired"})

    ol = OrcaLayer(api_key="sk_orca_TESTONLY")
    ol._client = httpx.Client(transport=httpx.MockTransport(handler), timeout=30.0)
    cursor = ol.wallet_changes(["0xa"])["cursor"]
    ol.wallet_changes(["0xa", "0xb"], cursor, min_usd=5, trades=False)
    assert seen == [{"wallets": ["0xa"]}, {"wallets": ["0xa", "0xb"], "cursor": "c2", "min_usd": 5, "trades": False}]
    with pytest.raises(APIError) as e:
        ol.wallet_changes(["0xa"], "c1")
    assert e.value.status_code == 410 and len(seen) == 3
    with pytest.raises(PremiumRequiredError):
        OrcaLayer(api_key="").wallet_changes(["0xa"])


def test_copy_calculator_names_defaults_and_both_bases():
    seen = []

    def mock():
        return httpx.Client(transport=httpx.MockTransport(lambda r: (seen.append(r), httpx.Response(200, json={"status": "ok"}))[1]), timeout=30.0)

    free, paid = OrcaLayer(api_key=""), OrcaLayer(api_key="sk_orca_TESTONLY")
    free._client, paid._client = mock(), mock()
    free.copy_calculator("0xa")
    old = OrcaLayer(api_key="")
    old._client = httpx.Client(transport=httpx.MockTransport(lambda r: httpx.Response(403, json={"detail": {"error": "Free covers the last 90 days", "code": "pro_dates"}})), timeout=30.0)
    with pytest.raises(AuthenticationError, match=r"needs a Premium API key \(HTTP 403\)\. Server said: Free covers the last 90 days\."):
        old.copy_calculator("0xa", since="2026-06-03")
    paid.copy_calculator("0xa", budget=500, bet=10, since="2026-06-03", until="2026-07-01", way="hand", category="ESPORTS", cap_cents=5, price_min=20, price_max=80, min_usd=100, rows=True, hold=True)
    assert str(seen[0].url) == "https://orcalayer.com/api/v2/wallet/0xa/copy-calculator?budget=1000&bet=50&way=bot"
    assert seen[1].url.path == "/api/public/v1/wallet/0xa/copy-calculator"
    assert dict(seen[1].url.params) == {"budget": "500", "bet": "10", "from": "2026-06-03", "to": "2026-07-01", "way": "hand", "category": "ESPORTS", "cap": "5",
                                        "price_min": "20", "price_max": "80", "min_usd": "100", "rows": "true", "hold": "true"}


def test_usage_needs_a_key_and_asks_for_recent_only_when_told():
    seen = []
    ol = OrcaLayer(api_key="sk_orca_TESTONLY")
    ol._client = httpx.Client(transport=httpx.MockTransport(lambda r: (seen.append(r), httpx.Response(200, json={"today": {}}))[1]), timeout=30.0)
    ol.usage()
    ol.usage(recent=20)
    assert [str(r.url).split("orcalayer.com")[1] for r in seen] == ["/api/public/v1/key/usage", "/api/public/v1/key/usage?recent=20"]
    with pytest.raises(PremiumRequiredError):
        OrcaLayer(api_key="").usage()


def test_other_writes_keep_the_client_timeout():
    seen = []
    ol = OrcaLayer(api_key="sk_orca_TESTONLY")
    ol._client = httpx.Client(transport=httpx.MockTransport(lambda r: (seen.append(r), httpx.Response(200, json={}))[1]), timeout=30.0)
    ol.cancel_trade(1)
    assert seen[0].extensions["timeout"]["read"] == 30.0
