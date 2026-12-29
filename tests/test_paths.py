"""An address or a name stays one piece of the path. Offline: a mock transport records the request."""

import httpx
import pytest

from orcalayer import OrcaLayer


def client(seen, key=None):
    ol = OrcaLayer(api_key=key)
    ol._client = httpx.Client(headers=ol._client.headers, transport=httpx.MockTransport(lambda r: seen.append(r.url.raw_path.decode()) or httpx.Response(200, json={"ok": 1})))
    return ol


CALLS = {
    "overview": (lambda c, x: c.wallet_overview(x), "/api/public/v1/wallet/{}/overview"),
    "year": (lambda c, x: c.wallet_year(x, 2026), "/api/public/v1/wallet/{}/year/2026"),
    "positions": (lambda c, x: c.wallet_positions(x), "/api/public/v1/wallet/{}/positions"),
    "calculator": (lambda c, x: c.copy_calculator(x), "/api/public/v1/wallet/{}/copy-calculator"),
    "market": (lambda c, x: c.market(x), "/api/public/v1/market/{}"),
    "backtest": (lambda c, x: c.backtest(x), "/api/public/v1/whale/{}/backtest"),
}


@pytest.mark.parametrize("name", CALLS)
@pytest.mark.parametrize(("given", "sent"), [
    ("0x1111111111111111111111111111111111111111", "0x1111111111111111111111111111111111111111"),
    ("swisstony", "swisstony"),
    ("will-btc-hit-100k-in-2026", "will-btc-hit-100k-in-2026"),
    ("a/../b?x=1#y", "a%2F..%2Fb%3Fx%3D1%23y"),
    ("100% luck", "100%25%20luck"),
    ("рибак", "%D1%80%D0%B8%D0%B1%D0%B0%D0%BA"),
    (8068337, "8068337"),
])
def test_one_piece(name, given, sent):
    seen = []
    call, path = CALLS[name]
    call(client(seen, "test-key"), given)
    assert seen[0].split("?")[0] == path.format(sent)


@pytest.mark.parametrize("bad", ["", " ", ".", ".."])
def test_nothing_is_asked_without_a_name(bad):
    seen = []
    with pytest.raises(ValueError):
        client(seen).wallet_overview(bad)
    assert seen == []
