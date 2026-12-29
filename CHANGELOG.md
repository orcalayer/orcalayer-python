# Changelog

## 0.2.19 (2026-12-29)

- An address, a wallet name or a market id is encoded as one piece of the request path: a `/`, `?`, `#` or `%` in it can no longer turn
  the request into another one. An empty value raises `ValueError` before anything is sent.

## 0.2.18 (2026-12-28)

- `smart_history(wallets, date=None)` (Premium): on which days up to 500 wallets were on the Smart Money list, day by day since
  2026-09-27, and with a date whether each of them was on it that day. For backtests: today's list is made of wallets that have won since.

## 0.2.17 (2026-12-27)

- A refused request says why in the server's words: `OrcaLayer API: Per bet: from $1 (HTTP 400)` instead of "Unexpected OrcaLayer API
  response" and a piece of JSON. The exception types, `status_code` and `body` are the same.
- On the server: closed positions include the ones a wallet never redeemed (`unclaimed`), and `pnl_7d` / `pnl_24h_realized` in the
  wallet overview are the last 7 full UTC days and the last one, up to the new `pnl_day`.

## 0.2.16 (2026-12-26)

- `copy_calculator(..., hold=True)`: every bet is kept to the settlement, the wallet's sales are not repeated.
- On the server: `min_usd` buys at the moment the wallet's purchases in a market reach the sum, at the price after that purchase. Before
  26 December 18:30 UTC it took the price after the first purchase of a bet that grew later, which made such results look better.

## 0.2.15 (2026-12-26)

- `copy_calculator(address, budget=1000, bet=50, ...)`: what a budget would have become copying a wallet with a fixed bet, 5 seconds,
  1, 5 or 30 minutes behind it, fees included. Without a key for the last 90 days; with a Premium key since 3 June 2026, with the entry
  price, the price limit and the list of bets.
- A request refused without a key now says that it needs one, and what the server said.

## 0.2.14 (2026-12-26)

- `wallet_changes(wallets, cursor)` (Premium): what up to 500 wallets traded since your last call, in one request. Send back the
  cursor of the last answer; nothing is skipped and nothing comes twice.

## 0.2.13 (2026-12-26)

- `usage(recent=0)`: requests today against the daily limit, 30 days, the errors of the last 7 days with what to do about each.
  Needs an API key; the call itself is free. The same page for people: https://orcalayer.com/settings/developer

## 0.2.12 (2026-12-25)

- `backtest_batch(addresses, ...)` (Premium): up to 50 wallets in one call. A summary over the whole period per wallet, by
  category too, and what the same stake on every resolved position would have made.
- `backtest(address, ...)` (Premium): the resolved positions of one wallet, page by page.

### API correction, 25 December 2026

This package had no method for these two calls before 0.2.12, so this concerns answers requested directly from the API.
Until 25 December the API's `/whale/{address}/backtest` showed some positions on the wrong side, with the result and the sign of the P&L
reversed, mostly positions last traded between October 2024 and May 2026. In `/whale/{address}/history`, `current_pnl` had the wrong sign for
positions the wallet had sold. Both are fixed on the server. If you saved answers from before 17:00 UTC that day, request them again. Which fields
changed: https://orcalayer.com/docs/api#backtest-correction

## 0.2.11 (2026-12-25)

- `wallet_year(address, year=2026)`: a wallet's year in review: realized P&L after exchange fees (`None` when it cannot
  be confirmed as complete), volume in dollars, markets traded and won, the best and the worst market. Free, no key:
  30 new wallets a day.

## 0.2.10 (2026-12-24)

- `price_chance(type, deadline, …)`: OrcaLayer's own chance for one Bitcoin / Ethereum price question by Kalshi's or
  Polymarket's settlement rules: a price at a time, between two prices, how high or low, X before Y.

## 0.2.9 (2026-12-24)

- `price_levels(ladder="daily", day="all")`: the noon-close levels of the whole week, or of one New York day
  (`day="2026-12-26"`). On the daily ladders `calibrated` carries OrcaLayer's own chance next to Polymarket's.

## 0.2.8 (2026-12-24)

- `price_levels(ladder="quarterly")`: one level by each quarter end of the coming year («Will Bitcoin hit $100k by
  June 30, 2027?»). Every level now carries `rule` (`touch` or `close_above`), `day` (daily ladders) and `quarter`
  (`2027-Q1`), and `options.computed_until` when well-quoted options end up to 7 days before the deadline.
- `target_vs_stop()`: `at_least` marks levels more than 3 (BTC) or 6 (ETH) typical moves away.

## 0.2.7 (2026-12-08)

- Track this trade (Premium): `track_trade(asset, side, target, stop, hours)` records a Bitcoin / Ethereum
  trade at the live price with the market odds of that moment; `my_trades()`, `trade_stats()` (do you
  beat the market? actual vs expected, the market's 90% range, edge) and `cancel_trade(id)` (within 60 s).
  Writes need an API key; they are never retried automatically.

## 0.2.6 (2026-12-08)

- `target_vs_stop(asset, side, target, stop, hours)` (Premium): for a Bitcoin / Ethereum long or short
  with a target and a stop, the chance that the price reaches the target first, the stop first, or
  neither within 1–24 hours — calibrated on 12 months of Binance 1-minute data, next to the options'
  own view; far levels are marked `at_least`.

## 0.2.5 (2026-11-26)

- `price_levels(ladder="daily_touch")`: the daily touch levels («Will Bitcoin reach $X on <day>?»), the
  same name `level_hits()` uses; their market ids work in `level_hit` webhook filters.

## 0.2.4 (2026-11-26)

- Price prediction (Premium): `price_levels()` — every Polymarket Bitcoin / Ethereum price level with
  the Polymarket chance next to the chance implied by options, their gap and its usual range, fill
  price at your size, maker share and Smart money 24h; `price_gap_history(market_id)` — hourly, up to
  30 days; `level_hits()` — levels Binance touched, with the Polymarket resolution, 15 days.

## 0.2.3 (2026-11-13)

- Package description and README: the client for the OrcaLayer Polymarket smart money and whale
  analytics API, an analytics layer on top of Polymarket's free Data API. No code changes.

## 0.2.2

- `market()`: one market's detail by market id, Polymarket slug or 0x condition id, with prices,
  the whale head-count, top teams per side, smart-money and all-whales invested capital per side and
  24h smart-money activity.

## 0.2.1 — 2026-07-02

- Public fallback is now sticky per client: after a key is rejected once on a
  public endpoint, later public calls skip auth and go straight to `/api/v2`,
  so a bad key no longer costs a doubled round-trip on every public call.
  Premium-only endpoints still send the key.
- Docs: example API keys use the real `sk_orca_` prefix.

## 0.2.0 — 2026-07-02

- Public fallback for rejected keys: when a bad, expired or non-Premium
  `api_key` is rejected (HTTP 401/403) on a **public** endpoint, the client now
  retries the call once anonymously against `/api/v2` and logs a one-time
  warning, instead of failing a call that works without a key. Premium-only
  endpoints (`whale_alerts`) still raise `AuthenticationError` at once.
- New `max_total_seconds` constructor option: an overall wall-clock budget
  across all retries for a single call. A retry that would sleep past the
  budget raises the pending typed error instead of blocking (worst-case
  202+429+502 chains could previously stall for minutes).
- `Retry-After` now also accepts an HTTP-date (RFC 9110), not just a number of
  seconds.
- `wallet_positions` docstring corrected: the API returns the full open-position
  set in one response and ignores `limit`/`offset` and ordering — page/sort
  client-side.

## 0.1.1 — 2026-06-13

- HTTP 202 contract for cold heavy wallets: one automatic retry after
  `Retry-After`, then `WalletComputingError` — a 202 body is never returned
  as wallet data. (Shipped in the repo after 0.1.0; first time on PyPI.)
- `RateLimitError` is raised immediately (no retries) when `Retry-After`
  exceeds 5 minutes — that signals the anonymous daily cap, not a burst.
- 502 retry budget is now independent of the 429 retry budget.
- New `APIError` for unhandled 4xx responses (404/400/422) and non-JSON
  bodies; carries `status_code` and `body`.
- `AuthenticationError` on public endpoints now notes that anonymous access
  is available.
- Type hints shipped (`py.typed`).
- `User-Agent` is now `orcalayer-python/<version>`.
- Tests: `pytest` runs offline tests only; live smoke tests are behind the
  `live` marker (`pytest -m live`).

## 0.1.0 — 2026-06-12

Initial release.

- `OrcaLayer` client with anonymous and Premium (Bearer key) access tiers.
- Methods: `leaderboard`, `wallet_overview`, `wallet_positions`, `markets`, `whale_alerts` (Premium).
- Automatic retry on HTTP 429 (honours `Retry-After`, exponential backoff) and single retry on 502.
- Typed exceptions: `PremiumRequiredError`, `AuthenticationError`, `RateLimitError`, `ServerError`.
