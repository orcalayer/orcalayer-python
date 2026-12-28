# orcalayer

[![CI](https://github.com/orcalayer/orcalayer-python/actions/workflows/ci.yml/badge.svg)](https://github.com/orcalayer/orcalayer-python/actions/workflows/ci.yml) [![PyPI](https://img.shields.io/pypi/v/orcalayer)](https://pypi.org/project/orcalayer/)

Python client for the [OrcaLayer](https://orcalayer.com) Polymarket smart money and whale analytics API: wallet P&L and win rate, open positions, the smart money leaderboard, market search and real-time whale alerts.

OrcaLayer is an analytics layer on top of Polymarket's free Data API: the official API returns raw trades, positions and P&L, and OrcaLayer returns what you would otherwise compute from them: win rate per resolved market, smart money, farmer and bot flags, smart money consensus on each market, and whale alerts. [What it adds over the official API](https://orcalayer.com/solutions/polymarket-smart-money-api).

## Install

```
pip install orcalayer
```

Requires Python 3.10+. Single dependency: `httpx`. For TypeScript there is the same client on npm: [`npm install orcalayer`](https://github.com/orcalayer/orcalayer-js).

## Quickstart

Three lines to a first result — no API key needed for public endpoints:

```python
from orcalayer import OrcaLayer

ol = OrcaLayer()
print(ol.leaderboard(limit=5))
```

Anonymous access is limited to 200 requests/min per IP, and wallet endpoints (`wallet_overview`, `wallet_positions`) additionally to 300 requests/day per IP. With a Premium API key ([get one here](https://orcalayer.com/pricing)) you get 600 req/min, no daily cap, and access to Premium endpoints such as whale alerts:

```python
ol = OrcaLayer(api_key="sk_orca_...")
alerts = ol.whale_alerts(minutes=30, min_usd=1000)
```

## Methods

| Method | Endpoint | Access |
|---|---|---|
| `leaderboard(sort, category, limit, ...)` | Smart-whale leaderboard with server-side filters | Public |
| `wallet_overview(address)` | Wallet profile + trading stats (accepts 0x address or nickname) | Public |
| `wallet_year(address, year=2026)` | A wallet's year in review: P&L after fees, volume, markets won, best and worst market | Public |
| `wallet_positions(address)` | Open positions — full set in one response (the API ignores `limit`/`offset` and ordering; sort client-side) | Public |
| `markets(q, category, min_volume, ...)` | Market search (accepts free text or a Polymarket URL) | Public |
| `market(id)` | One market: prices, smart-money consensus and the largest holders (id, slug or condition id) | Public |
| `copy_calculator(address, budget, bet, ...)` | What a budget would have become copying a wallet with a fixed bet, fees included: the last 90 days; with a Premium key since June 2026, with every bet | Public |
| `whale_alerts(minutes, min_usd, ...)` | Recent smart-whale trades feed | Premium |
| `wallet_changes(wallets, cursor)` | What up to 500 wallets traded since your last call, in one request | Premium |
| `smart_history(wallets, date=...)` | On which days up to 500 wallets were on the Smart Money list, since September 2026: for backtests | Premium |
| `backtest_batch(addresses, stake_usd=100, ...)` | Resolved positions of up to 50 wallets in one call: totals by category and the result of copying them at an equal stake | Premium |
| `backtest(address, since, until, ...)` | One wallet's resolved positions, page by page | Premium |
| `usage(recent=0)` | Your API usage today against the limit, 30 days, errors with what to do | Any API key |
| `price_chance(type, deadline, asset, level, low, high, rule)` | Our own chance for one BTC / ETH price question by Kalshi's or Polymarket's rules | Premium |
| `price_levels(asset, ladder, direction, size_usd)` | BTC / ETH price levels: Polymarket vs options, gap and usual range, fill at size | Premium |
| `price_gap_history(market_id, days)` | Hourly Polymarket / options / gap for one level, 30 days | Premium |
| `level_hits(asset, since, limit)` | BTC / ETH levels Binance touched, with the Polymarket resolution | Premium |
| `target_vs_stop(asset, side, target, stop, hours)` | BTC / ETH trade: chance the target, the stop or neither is hit first within 1–24 h | Premium |
| `track_trade(asset, side, target, stop, hours)` | Record a BTC / ETH trade at the live price with the market odds of that moment | Premium |
| `my_trades(status, since, limit)` · `trade_stats()` · `cancel_trade(id)` | Your tracked trades, do you beat the market, cancel within 60 s | Premium |

All methods return the JSON response as a plain `dict`, exactly as the API sends it. Full field reference: [orcalayer.com/docs](https://orcalayer.com/docs).

## Examples

Runnable scripts in [examples/](examples/) — each is self-contained and runs against the live API:

| Script | What it does | Key |
|---|---|---|
| [find_top_whales.py](examples/find_top_whales.py) | Top smart-money whales in a category, via the leaderboard | No |
| [track_wallet.py](examples/track_wallet.py) | A wallet's profile, stats and open positions | No |
| [find_consensus_markets.py](examples/find_consensus_markets.py) | Markets where smart whales are clustering, with filters | No |
| [whale_alerts_feed.py](examples/whale_alerts_feed.py) | Recent smart-whale trades feed (shows the Premium path) | Yes |

A complete program on the API: [polymarket-copy-bot](https://github.com/orcalayer/polymarket-copy-bot) follows one wallet live, on paper only.

## Behavior notes

- **Rate limits**: on HTTP 429 the client reads `Retry-After` and retries with exponential backoff (default 3 attempts). Disable with `OrcaLayer(retry_on_rate_limit=False)`. A `Retry-After` beyond 5 minutes signals the anonymous daily cap rather than a burst — the client then raises `RateLimitError` immediately instead of retrying.
- **Transient 502** responses are retried once automatically.
- **Premium endpoints without a key** raise `PremiumRequiredError` with a link to [pricing](https://orcalayer.com/pricing) — no network call is made.
- **A rejected key on a public endpoint** (HTTP 401/403) does not fail the call: the client retries once anonymously against the public surface (lower rate limits) and logs a one-time warning. Premium-only endpoints (`whale_alerts`) still raise `AuthenticationError`. So a bad, expired or non-Premium key never breaks a call that works without one.
- **Overall retry budget**: `OrcaLayer(max_total_seconds=N)` caps the total time spent sleeping across a single call's retries — a back-off that would exceed the budget raises the pending typed error instead of blocking. Unset (the default) means no cap, so a worst-case 202 + 429 + 502 chain can sleep for minutes; set it when you need a bounded call.
- **Wallet overview freshness**: responses include `as_of` (data timestamp) and `degraded` (heavy side-stats timed out, core stats still present).
- **Cold heavy wallets** answer HTTP 202 while their stats are computed server-side. The client retries once automatically after the server's `Retry-After` interval; if the wallet is still not ready it raises `WalletComputingError` (carrying `retry_after`) so a 202 body is never mistaken for wallet data.

## Errors

All exceptions inherit from `orcalayer.OrcaLayerError`, so one `except` catches everything:

```python
from orcalayer import OrcaLayer, OrcaLayerError, RateLimitError

ol = OrcaLayer()
try:
    data = ol.wallet_overview("0x...")
except RateLimitError as e:
    print(f"rate limited, retry in {e.retry_after:.0f}s")
except OrcaLayerError as e:
    print(f"request failed: {e}")
```

| Exception | Raised on |
|---|---|
| `PremiumRequiredError` | Premium endpoint called without a key (no network call made) |
| `AuthenticationError` | Key rejected (HTTP 401/403) on a Premium-only endpoint — on public endpoints a rejected key falls back to anonymous access instead of raising |
| `RateLimitError` | HTTP 429 after retries, or immediately for the daily cap; carries `retry_after` |
| `WalletComputingError` | Heavy wallet still computing (HTTP 202 twice); carries `retry_after` |
| `APIError` | Unhandled 4xx (404/400/422) or a non-JSON body; carries `status_code` and `body` |
| `ServerError` | Unexpected 5xx |

The package ships type hints (`py.typed`).

## License

MIT. See [LICENSE](LICENSE).

Data is provided for informational purposes only and is not financial advice.
