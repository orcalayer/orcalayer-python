"""OrcaLayer API client.

Two access tiers, selected automatically by whether an API key is given:

* Anonymous  — public endpoints under ``/api/v2`` (200 requests/min per IP).
* Premium    — same data plus Premium endpoints under ``/api/public/v1``
               with ``Authorization: Bearer`` auth (600 requests/min per key).

All methods return the JSON response as a plain ``dict`` — exactly what the
API sends, no client-side reshaping.
"""

from __future__ import annotations

import logging
import time
from datetime import datetime, timezone
from email.utils import parsedate_to_datetime
from typing import Any
from urllib.parse import quote

import httpx

from ._version import __version__
from .errors import (
    APIError,
    AuthenticationError,
    OrcaLayerError,
    PremiumRequiredError,
    RateLimitError,
    ServerError,
    WalletComputingError,
)

DEFAULT_BASE_URL = "https://orcalayer.com"
PUBLIC_PREFIX = "/api/v2"
PREMIUM_PREFIX = "/api/public/v1"
USER_AGENT = f"orcalayer-python/{__version__}"


def _seg(value: Any) -> str:
    """One piece of a path: whatever is passed as an address, a name or an id stays that one piece."""
    text = str(value).strip()
    if text in ("", ".", ".."):
        raise ValueError(f"not an address, a name or an id: {value!r}")
    return quote(text, safe="")


class OrcaLayer:
    """Client for the OrcaLayer API.

    Args:
        api_key: Premium API key. Omit for anonymous access to public
            endpoints; Premium endpoints then raise ``PremiumRequiredError``.
        base_url: API host. Defaults to ``https://orcalayer.com``.
        timeout: Per-request timeout in seconds.
        retry_on_rate_limit: When True (default), HTTP 429 responses are
            retried using the server's ``Retry-After`` header with
            exponential backoff. Set False to raise ``RateLimitError``
            immediately.
        max_retries: Maximum retry attempts for 429 responses.
        max_total_seconds: Optional overall wall-clock budget across all retries
            for a single call. When a retry would sleep past this budget the
            pending typed error (``WalletComputingError`` / ``RateLimitError`` /
            ``ServerError``) is raised instead of blocking. ``None`` (default) =
            no overall cap (each request is still bounded by ``timeout``).
        user_agent_suffix: Optional token appended to the ``User-Agent``
            header (e.g. ``orcalayer-mcp/0.1.1``) so server-side logs can
            attribute traffic to a specific frontend. Omit for plain SDK use.

    A bad or non-Premium ``api_key`` no longer breaks public calls: if a key is
    rejected (401/403) on a non-Premium-only endpoint, the client retries once
    anonymously against the public surface and logs a one-time warning.

    Example:
        >>> from orcalayer import OrcaLayer
        >>> ol = OrcaLayer()
        >>> top = ol.leaderboard(limit=10)
    """

    def __init__(
        self,
        api_key: str | None = None,
        *,
        base_url: str = DEFAULT_BASE_URL,
        timeout: float = 30.0,
        retry_on_rate_limit: bool = True,
        max_retries: int = 3,
        max_total_seconds: float | None = None,
        user_agent_suffix: str | None = None,
    ):
        self.api_key = api_key
        self.base_url = base_url.rstrip("/")
        self.retry_on_rate_limit = retry_on_rate_limit
        self.max_retries = max_retries
        self.max_total_seconds = max_total_seconds
        self._warned_public_fallback = False
        self._public_fallback_sticky = False
        user_agent = (
            f"{USER_AGENT} {user_agent_suffix}" if user_agent_suffix else USER_AGENT
        )
        headers = {"User-Agent": user_agent, "Accept": "application/json"}
        if api_key:
            headers["Authorization"] = f"Bearer {api_key}"
        self._client = httpx.Client(timeout=timeout, headers=headers)

    # ── HTTP core ────────────────────────────────────────────────────────

    def _get(
        self,
        path: str,
        params: dict[str, Any] | None = None,
        *,
        premium_only: bool = False,
        poll: bool = True,
    ) -> dict:
        """GET ``path`` (no leading slash) and return the parsed JSON dict.

        With an API key every call is routed through the Premium surface
        (``/api/public/v1``, Bearer auth, higher rate limit). Without a key,
        public endpoints go to ``/api/v2`` and Premium-only endpoints raise
        ``PremiumRequiredError``.

        If a key is rejected (HTTP 401/403) on a **non**-Premium-only endpoint,
        the client retries the call once anonymously against the public
        ``/api/v2`` surface (lower rate limits) and logs a one-time warning, so
        a bad or expired key never breaks a call that would work without one.
        Premium-only endpoints keep raising ``AuthenticationError`` at once.

        ``poll`` controls cold-wallet (HTTP 202) handling. When True (default)
        the client waits one ``Retry-After`` interval and retries once before
        raising ``WalletComputingError``. When False it raises immediately on
        the first 202 without sleeping — for callers (e.g. an MCP server) that
        must stay non-blocking and surface a "computing, retry later" notice.

        When ``max_total_seconds`` is set, a retry that would sleep past that
        overall budget raises the pending typed error instead of blocking.
        """
        if premium_only and not self.api_key:
            raise PremiumRequiredError(path)
        clean = {k: v for k, v in (params or {}).items() if v is not None}
        deadline = (
            None if self.max_total_seconds is None
            else time.monotonic() + self.max_total_seconds
        )

        # Once a key has been rejected on a public endpoint, skip auth on later
        # public calls too, so a bad key does not cost a doubled round-trip every
        # time. Premium-only endpoints still send the key.
        use_auth = bool(self.api_key) and not (self._public_fallback_sticky and not premium_only)
        fell_back = False
        attempt = 0
        retried_202 = False
        retried_502 = False
        while True:
            prefix = PREMIUM_PREFIX if use_auth else PUBLIC_PREFIX
            url = f"{self.base_url}{prefix}/{path}"
            request = self._client.build_request("GET", url, params=clean)
            if not use_auth:
                # Anonymous call: drop the Bearer header the client carries.
                request.headers.pop("Authorization", None)
            try:
                resp = self._client.send(request)
            except httpx.HTTPError as exc:
                raise OrcaLayerError(f"Request to {url} failed: {exc}") from exc

            if resp.status_code == 202:
                # Cold heavy wallet: stats are being computed server-side.
                # With poll=True, one automatic retry after Retry-After, then a
                # typed error so callers never mistake the 202 body for real
                # data. With poll=False, raise at once without sleeping.
                retry_after = _retry_after_seconds(resp)
                if not poll or retried_202:
                    raise WalletComputingError(retry_after)
                retried_202 = True
                self._sleep_within(
                    min(retry_after, 60), deadline, WalletComputingError(retry_after)
                )
                continue

            if resp.status_code == 429:
                retry_after = _retry_after_seconds(resp)
                # A Retry-After beyond 5 minutes signals a daily quota, not a
                # sliding-window burst — retrying within this process is futile.
                if (
                    not self.retry_on_rate_limit
                    or attempt >= self.max_retries
                    or retry_after > 300
                ):
                    raise RateLimitError(retry_after, _detail(resp))
                # Server window is sliding 60s; honour Retry-After and add
                # exponential backoff across attempts so bursts drain cleanly.
                self._sleep_within(
                    min(max(retry_after, 2.0 ** attempt), 120.0),
                    deadline,
                    RateLimitError(retry_after, _detail(resp)),
                )
                attempt += 1
                continue

            if resp.status_code == 502 and not retried_502:
                # Transient gateway hiccup: a single retry, independent of
                # the 429 retry budget (a 429->502 sequence gets both).
                retried_502 = True
                self._sleep_within(1, deadline, ServerError(502, resp.text))
                continue

            if resp.status_code in (401, 403):
                # A key rejected on a non-Premium-only endpoint: fall back to
                # anonymous public access once, rather than failing a call that
                # would have worked without a key at all.
                if not premium_only and use_auth and not fell_back:
                    fell_back = True
                    use_auth = False
                    self._public_fallback_sticky = True
                    self._warn_public_fallback(resp.status_code)
                    continue
                needs_key = resp.status_code == 403 and not self.api_key   # free for everyone, this setting of it is not
                hint = (
                    "" if premium_only or needs_key
                    else "Note: this endpoint also works without an API key "
                         "(anonymous access, lower limits)."
                )
                raise AuthenticationError(resp.status_code, _detail(resp), hint=hint, had_key=not needs_key)

            if resp.status_code >= 500:
                raise ServerError(resp.status_code, resp.text)

            if resp.status_code >= 400:
                # 404/400/422 and friends — typed, with the body preserved.
                raise APIError(resp.status_code, resp.text, said=_detail(resp))

            try:
                return resp.json()
            except ValueError as exc:
                raise APIError(
                    resp.status_code, resp.text, note="Response body is not valid JSON."
                ) from exc

    def _premium_write(self, method: str, path: str, body: dict[str, Any] | None = None, *, timeout: float | None = None) -> dict:
        """POST / DELETE on a Premium endpoint (0.2.7, «Track this trade»). Always with the key, no anonymous fallback and no
        automatic retry: a write must not run twice."""
        if not self.api_key:
            raise PremiumRequiredError(path)
        url = f"{self.base_url}{PREMIUM_PREFIX}/{path}"
        try:
            resp = self._client.request(method, url, json=body, timeout=timeout if timeout is not None else httpx.USE_CLIENT_DEFAULT)
        except httpx.HTTPError as exc:
            raise OrcaLayerError(f"Request to {url} failed: {exc}") from exc
        if resp.status_code == 429:
            raise RateLimitError(_retry_after_seconds(resp), _detail(resp))
        if resp.status_code in (401, 403):
            raise AuthenticationError(resp.status_code, _detail(resp), hint="")
        if resp.status_code >= 500:
            raise ServerError(resp.status_code, resp.text)
        if resp.status_code >= 400:
            raise APIError(resp.status_code, resp.text, said=_detail(resp))
        try:
            return resp.json()
        except ValueError as exc:
            raise APIError(resp.status_code, resp.text, note="Response body is not valid JSON.") from exc

    def _sleep_within(
        self, seconds: float, deadline: float | None, on_timeout: OrcaLayerError
    ) -> None:
        """Sleep ``seconds`` unless it would pass the overall deadline — then
        raise the pending typed error instead of blocking past the budget."""
        if deadline is not None and time.monotonic() + seconds > deadline:
            raise on_timeout
        time.sleep(seconds)

    def _warn_public_fallback(self, status_code: int) -> None:
        """Warn once per client that a rejected key fell back to public access."""
        if self._warned_public_fallback:
            return
        self._warned_public_fallback = True
        logging.getLogger("orcalayer").warning(
            "API key rejected (HTTP %s) on the Premium surface; falling back to "
            "anonymous public access at lower rate limits. If you expect Premium "
            "access, check your key at https://orcalayer.com/settings.",
            status_code,
        )

    # ── Public endpoints (work with or without a key) ────────────────────

    def leaderboard(
        self,
        *,
        sort: str = "pnl",
        category: str | None = None,
        filter: str = "smart",
        limit: int = 50,
        offset: int = 0,
        min_markets: int | None = None,
        min_wr: float | None = None,
        min_pnl: float | None = None,
        min_profit_factor: float | None = None,
        max_avg_entry: float | None = None,
        max_sports_pct: float | None = None,
    ) -> dict:
        """Smart-whale leaderboard.

        Args:
            sort: ``pnl`` (default), ``win_rate``, ``volume`` or ``trades``.
            category: Market category filter (e.g. ``Crypto``, ``Sports``).
            filter: ``smart`` (curated whales, default) or ``all``.
            limit / offset: Pagination.
            min_markets, min_wr, min_pnl, min_profit_factor, max_avg_entry,
            max_sports_pct: Optional numeric screens, applied server-side.
        """
        return self._get(
            "whales/leaderboard",
            {
                "sort": sort,
                "category": category,
                "filter": filter,
                "limit": limit,
                "offset": offset,
                "min_markets": min_markets,
                "min_wr": min_wr,
                "min_pnl": min_pnl,
                "min_profit_factor": min_profit_factor,
                "max_avg_entry": max_avg_entry,
                "max_sports_pct": max_sports_pct,
            },
        )

    def wallet_overview(self, address: str, *, poll: bool = True) -> dict:
        """Wallet profile and trading stats.

        ``address`` is a 0x wallet address or an OrcaLayer nickname.
        The response carries ``as_of`` (data timestamp, epoch seconds) and
        ``degraded`` (True when heavy side-stats timed out; core stats are
        still present). A cold heavy wallet answers HTTP 202 while its stats
        are computed.

        ``poll`` (default True): wait one ``Retry-After`` interval and retry
        once, then raise ``WalletComputingError`` if still not ready. Set
        False to raise ``WalletComputingError`` immediately on the first 202
        without blocking — for non-blocking callers that surface a
        "computing, retry later" notice themselves.
        """
        return self._get(f"wallet/{_seg(address)}/overview", poll=poll)

    def wallet_year(self, address: str, year: int = 2026) -> dict:
        """A wallet's year on Polymarket (free, no key: 30 new wallets a day).

        ``realized_pnl_usd`` is after exchange fees and is ``None`` when ``pnl_complete`` is False: the result could not be
        confirmed as complete. ``won_share`` needs 10 resolved markets. ``best_market`` and ``worst_market`` are results of the
        whole position, including trades made before the year. ``status`` is ``"no_activity"`` for a wallet without trades in the
        year. The first call for a wallet takes 2-5 s, up to half a minute for very active ones; use a client with
        ``timeout=60`` for those.

        ``address`` must be a 0x address; only 2026 is available.
        """
        return self._get(f"wallet/{_seg(address)}/year/{int(year)}")

    def wallet_positions(self, address: str, *, limit: int = 200, offset: int = 0) -> dict:
        """Open positions for a wallet.

        Returns the wallet's full set of open positions in one response, under
        ``positions`` (with a ``count``). Note: the API currently **ignores**
        ``limit`` and ``offset`` and does **not** guarantee ordering — do any
        paging or sorting (e.g. by ``current_value``, descending) client-side.
        The parameters are accepted for forward compatibility.
        """
        return self._get(
            f"wallet/{_seg(address)}/positions", {"limit": limit, "offset": offset}
        )

    def copy_calculator(
        self,
        address: str,
        *,
        budget: float = 1000,
        bet: float = 50,
        since: str | None = None,
        until: str | None = None,
        way: str = "bot",
        category: str | None = None,
        cap_cents: float = 2,
        price_min: float | None = None,
        price_max: float | None = None,
        min_usd: float | None = None,
        rows: bool = False,
        hold: bool = False,
    ) -> dict:
        """What a budget would have become copying this wallet: one bet of a fixed size per market, on the first side it bought,
        out when it sold the same share or at settlement, the taker fee included.

        Without a key: the last 90 days, 20 new wallets an hour. With a Premium key: since 2026-06-03, and the settings marked
        Premium. Read ``status`` first: ``ok`` has ``result`` (your money), ``own`` (the same bets at the wallet's own price),
        ``ways`` and ``chart``; ``few``, ``maker``, ``many`` and ``too_many`` say why there is no number; ``busy`` = ask again in
        a minute. Past results do not predict the next period.

        Args:
            address: 0x address or nickname.
            budget, bet: USD; the bet is the same in every market and does not grow with the profit.
            since, until: ``"YYYY-MM-DD"`` (UTC); 90 days ago and today by default.
            way: ``"bot"`` (5 seconds behind the wallet, 10 during a game), ``"hand"`` (1 minute), ``"later5"`` or ``"later30"``.
            category: for example ``"ESPORTS"`` or ``"SPORTS,CRYPTO"``.
            cap_cents: dearer than the wallet's price by more than this is not bought (other than 2: Premium).
            price_min, price_max: the wallet's entry price, cents (Premium).
            min_usd: buy only when the wallet's purchases in a market have reached this sum, at the price after that
                purchase (Premium).
            rows: also return every bet with what happened to it (Premium).
            hold: keep every bet to the settlement instead of selling when the wallet sells.
        """
        return self._get(f"wallet/{_seg(address)}/copy-calculator", {
            "budget": budget, "bet": bet, "from": since, "to": until, "way": way, "category": category, "cap": None if cap_cents == 2 else cap_cents,
            "price_min": price_min, "price_max": price_max, "min_usd": min_usd, "rows": "true" if rows else None,
            "hold": "true" if hold else None})

    def markets(
        self,
        q: str = "",
        *,
        category: str | None = None,
        limit: int = 50,
        offset: int = 0,
        min_volume: float | None = None,
        min_whales: int | None = None,
        price_min: int | None = None,
        price_max: int | None = None,
    ) -> dict:
        """Search or browse markets.

        Args:
            q: Free-text query; also accepts a Polymarket URL or slug.
            category: ``Crypto`` | ``Geopolitics`` | ``Sports`` | ``Politics``
                | ``Economics`` | ``Tech/AI``.
            min_volume: Minimum market volume in USD.
            min_whales: Minimum count of smart whales in the market.
            price_min / price_max: YES price band in cents (0-100).
        """
        return self._get(
            "markets/search",
            {
                "q": q,
                "category": category,
                "limit": limit,
                "offset": offset,
                "min_volume": min_volume,
                "min_whales": min_whales,
                "price_min": price_min,
                "price_max": price_max,
            },
        )

    def market(self, market: str) -> dict:
        """One market's detail: prices, smart-money consensus and whale teams.

        Args:
            market: Market id, Polymarket slug, or 0x condition id — the
                endpoint resolves all three.

        Returns the market record (question, YES/NO prices, volume, end date),
        the smart-whale head-count consensus (``whales``), the top whale teams
        per side (``yes_team`` / ``no_team``), uncapped per-side totals —
        smart-money capital (``yes_team_total_invested`` /
        ``no_team_total_invested``) and all-tracked-whales capital
        (``yes_team_size_total_invested`` / ``no_team_size_total_invested``) —
        plus 24h smart-money activity (``smart_money_24h``).
        """
        return self._get(f"market/{_seg(market)}")

    # ── Premium endpoints (API key required) ─────────────────────────────

    def whale_alerts(
        self,
        *,
        minutes: int = 10,
        wallet: str | None = None,
        market_id: str | None = None,
        min_usd: float = 10,
        smart_only: bool = True,
        limit: int = 50,
        category: str | None = None,
    ) -> dict:
        """Recent smart-whale trades (Premium).

        Args:
            minutes: Lookback window, max 1440 (24h).
            wallet: Filter to one wallet address.
            market_id: Filter to one market.
            min_usd: Minimum trade size in USD.
            smart_only: Only curated smart whales (default True).
        """
        return self._get(
            "whale-alerts",
            {
                "minutes": minutes,
                "wallet": wallet,
                "market_id": market_id,
                "min_usd": min_usd,
                "smart_only": smart_only,
                "limit": limit,
                "category": category,
            },
            premium_only=True,
        )

    def price_levels(
        self,
        *,
        asset: str = "all",
        ladder: str | None = None,
        direction: str | None = None,
        size_usd: float = 1000,
        day: str | None = None,
    ) -> dict:
        """Polymarket Bitcoin / Ethereum price levels with OrcaLayer's numbers (Premium).

        Every open level: the Polymarket chance next to the chance implied by options, their gap
        (options − Polymarket) and its usual 10–90% range, the fill price at ``size_usd`` with a
        ``thin`` flag, the maker share of 24h volume and Smart money 24h. Updated every 15 s.

        Args:
            asset: ``"BTC"``, ``"ETH"`` or ``"all"``.
            ladder: Comma-separated ``weekly``, ``monthly``, ``year``, ``quarterly`` (by each quarter end of the
                coming year), ``daily``, ``daily_touch``
                (reach / dip to a level on one day; the ids work in level_hit webhook filters); None for all.
            direction: ``"up"`` (reach) or ``"down"`` (dip to); None for both.
            size_usd: Order size for the fill estimate, USD 100–25,000.
            day: Daily ladders only: a New York day ``YYYY-MM-DD`` or ``"all"`` (noon closes up to a week ahead);
                None = the nearest noon close and today's touch levels.
        """
        return self._get(
            "price-prediction/levels",
            {"asset": asset, "ladder": ladder, "direction": direction, "size_usd": size_usd, "day": day},
            premium_only=True,
        )

    def price_gap_history(self, market_id: str, *, days: int = 30) -> dict:
        """Hourly Polymarket chance, options chance and their gap for one price level, up to 30 days (Premium).

        Args:
            market_id: Polymarket market id from :meth:`price_levels`.
            days: 1–30.
        """
        return self._get(f"price-prediction/levels/{_seg(market_id)}/gap-history", {"days": days}, premium_only=True)

    def price_chance(
        self,
        type: str,
        deadline: str,
        *,
        asset: str = "BTC",
        level: float | None = None,
        low: float | None = None,
        high: float | None = None,
        side: str | None = None,
        rule: str = "kalshi",
        opened: str | None = None,
    ) -> dict:
        """OrcaLayer's own chance for one Bitcoin / Ethereum price question, by Kalshi's or Polymarket's rules (Premium).

        Args:
            type: ``"at_time"``, ``"range"``, ``"touch"`` or ``"before"`` (the lower price before the upper one).
            deadline: New York day ``YYYY-MM-DD`` or an ISO time with its zone.
            asset: ``"BTC"`` or ``"ETH"``.
            level: at_time and touch: the price, USD.
            low, high: range and before: the two prices.
            side: at_time: ``"above"`` (default) or ``"below"``.
            rule: ``"kalshi"`` or ``"polymarket"``.
            opened: touch and before: the day the market opened, to see whether a price was already reached.
        """
        return self._get(
            "price-prediction/chance",
            {"asset": asset, "type": type, "rule": rule, "level": level, "low": low, "high": high, "side": side, "deadline": deadline, "opened": opened},
            premium_only=True,
        )

    def level_hits(self, *, asset: str = "all", since: str | None = None, limit: int = 100) -> dict:
        """Bitcoin / Ethereum price levels Binance touched by the markets' own rule, newest first, 15 days (Premium).

        Args:
            asset: ``"BTC"``, ``"ETH"`` or ``"all"``.
            since: ISO time; only touches after it (poll with the newest ``touched_at`` you have).
            limit: 1–500.
        """
        return self._get("price-prediction/level-hits", {"asset": asset, "since": since, "limit": limit}, premium_only=True)

    def target_vs_stop(
        self,
        asset: str,
        side: str,
        target: float,
        stop: float,
        hours: int = 3,
    ) -> dict:
        """Which comes first within ``hours``: the target, the stop or neither (Premium).

        For a Bitcoin / Ethereum long or short with a target and a stop: the chance that the Binance
        price reaches the target first, the stop first, or neither, three numbers that add up to 1.
        ``data.calibrated`` = options volatility with the hour-of-day profile and volatility regimes,
        fitted on 12 months of Binance 1-minute data; ``data.options_view`` = the options' own view.
        ``data.target.at_least`` / ``data.stop.at_least`` = the level is more than 3 (BTC) or 6 (ETH) typical moves
        away, so its chance is a lower bound. Market-implied odds, not advice.

        Args:
            asset: ``"BTC"`` or ``"ETH"``.
            side: ``"long"`` (target above the price, stop below) or ``"short"`` (target below, stop above).
            target: Target price, USD (Binance).
            stop: Stop price, USD (Binance).
            hours: Window, whole hours 1–24.
        """
        return self._get(
            "price-prediction/race",
            {"asset": asset, "side": side, "target": target, "stop": stop, "hours": hours},
            premium_only=True,
        )

    def backtest(
        self,
        address: str,
        *,
        limit: int = 500,
        offset: int = 0,
        since: str | None = None,
        until: str | None = None,
        slug_prefix: str | None = None,
    ) -> dict:
        """A wallet's resolved positions, newest first: side, entry price, result and P&L after fees (Premium).

        Only what the wallet still held when the market closed. ``summary`` covers the returned page; for whole wallets use
        :meth:`backtest_batch`. ``has_more`` tells whether another ``offset`` is needed.

        Args:
            address: 0x address.
            limit: 1-1000 positions.
            since, until: ``"YYYY-MM-DD"`` (UTC), by the wallet's last trade in the market.
            slug_prefix: market slug prefix, for example ``"mlb-"``.
        """
        return self._get(f"whale/{_seg(address)}/backtest", {"limit": limit, "offset": offset, "since": since, "until": until, "slug_prefix": slug_prefix}, premium_only=True)

    def backtest_batch(
        self,
        addresses: list[str],
        *,
        since: str | None = None,
        until: str | None = None,
        slug_prefix: str | None = None,
        stake_usd: float = 100,
        slippage_cents: float = 1,
        include_positions: bool = False,
        positions_limit: int = 100,
    ) -> dict:
        """The backtest of up to 50 wallets in one call (Premium).

        Per wallet in ``results``: ``summary`` over the whole selected period, by category too, and ``copy``: what the same
        ``stake_usd`` on every resolved position would have made, bought at the wallet's average entry price plus
        ``slippage_cents`` and held until the market resolved. Read ``assumptions`` in the answer: past results, not a promise.

        Check ``status`` of each wallet: ``ok``, ``not_found``, ``error``, or ``computing`` (a very large wallet, repeat the call
        after ``retry_after_seconds``). Each wallet counts as one request of the daily limit; two batches at a time. One call can
        take half a minute, so it waits up to 90 seconds whatever the client's ``timeout``. Not retried by itself.
        """
        body = {"addresses": list(addresses), "since": since, "until": until, "slug_prefix": slug_prefix, "stake_usd": stake_usd, "slippage_cents": slippage_cents,
                "include_positions": include_positions, "positions_limit": positions_limit}
        return self._premium_write("POST", "whales/backtest/batch", {k: v for k, v in body.items() if v is not None}, timeout=90.0)

    def wallet_changes(
        self,
        wallets: list[str],
        cursor: str | None = None,
        *,
        since: int | None = None,
        min_usd: float = 0,
        trades: bool = True,
    ) -> dict:
        """What up to 500 wallets traded since your last call (Premium), instead of asking for their positions again.

        Send back ``cursor`` of the last answer; without it the feed starts from now, or from ``since``. ``changed`` has one row
        for each wallet that traded, ``trades`` the trades, oldest first. ``has_more`` = ask again at once, otherwise after
        ``next_poll_s`` seconds. Nothing is skipped and nothing comes twice. One call is one request of the limits.
        A cursor older than 24 hours raises :class:`APIError` (HTTP 410): read the positions again, start without a cursor.

        Args:
            wallets: 0x addresses, up to 500; the list may change between calls.
            cursor: the cursor of the last answer, unchanged.
            since: instead of a cursor, Unix seconds within the last 24 hours.
            min_usd: leaves smaller trades out of ``trades``; ``changed`` counts all of them.
            trades: ``False`` returns only which wallets changed.
        """
        body = {"wallets": list(wallets), "cursor": cursor, "since": since, "min_usd": min_usd or None, "trades": None if trades else False}
        return self._premium_write("POST", "wallets/changes", {k: v for k, v in body.items() if v is not None})

    def smart_history(self, wallets: list[str], date: str | None = None) -> dict:
        """On which days up to 500 wallets were on the Smart Money list, since 2026-09-27 (Premium).

        For backtests: today's list is made of wallets that have won since, so it should not pick the wallets of a past day.
        ``wallets`` has one row for each wallet: ``periods`` (``from`` and ``to``, both included; ``to`` = ``None`` means still on
        the list, ``or_earlier`` that it was on it before the first day kept) and ``days_smart``. ``big_changes`` are the days
        when the list was recalculated and thousands of wallets came or left at once: that is not trading. One call is one
        request of the limits.

        Args:
            wallets: 0x addresses, up to 500.
            date: a day as ``YYYY-MM-DD``; every wallet then also gets ``smart_on_date``: was it on the list early that day (UTC).
        """
        body = {"wallets": list(wallets), "date": str(date) if date else None}
        return self._premium_write("POST", "wallets/smart-history", {k: v for k, v in body.items() if v is not None})

    def track_trade(
        self,
        asset: str,
        side: str,
        target: float,
        stop: float,
        hours: int = 3,
        *,
        source: str = "api",
    ) -> dict:
        """Record a Bitcoin / Ethereum trade NOW against the market odds (Premium; an API key, not an OAuth token).

        The Binance price at this moment is the entry; the market odds of this second (target first /
        stop first / neither within ``hours``) are stored with it. The trade resolves by itself from
        Binance candles (a target and a stop in the same candle count as the stop) and arrives as the
        ``trade_resolved`` webhook. Cancel only within 60 seconds (:meth:`cancel_trade`); after that it
        stays in your statistics. Up to 50 open trades, 200 per 24 hours.

        Args:
            asset: ``"BTC"`` or ``"ETH"``.
            side: ``"long"`` (target above the price, stop below) or ``"short"``.
            target: Target price, USD (Binance).
            stop: Stop price, USD (Binance).
            hours: Window, whole hours 1–24.
            source: ``"api"`` (default) or ``"mcp"`` — only labels the trade.
        """
        return self._premium_write("POST", "price-prediction/trades",
                                   {"asset": asset, "side": side, "target": target, "stop": stop, "hours": hours, "source": source})

    def my_trades(self, *, status: str = "all", since: str | None = None, limit: int = 100) -> dict:
        """Your tracked trades, newest first: setup, market odds at entry, result and how long it took (Premium).

        Args:
            status: ``"open"``, ``"closed"`` or ``"all"``.
            since: ISO time; only trades opened after it.
            limit: 1–500.
        """
        return self._get("price-prediction/trades", {"status": status, "since": since, "limit": limit}, premium_only=True)

    def trade_stats(self) -> dict:
        """Do you beat the market? Closed trades vs the counts the market expected at entry, the market's 90% range of
        the target count, edge = actual / expected targets; by coin, side and window (Premium). Fewer than 30 closed
        trades: verdict ``too_few``."""
        return self._get("price-prediction/trades/stats", premium_only=True)

    def cancel_trade(self, trade_id: int) -> dict:
        """Cancel a tracked trade within 60 seconds of recording (Premium; an API key, not an OAuth token)."""
        return self._premium_write("DELETE", f"price-prediction/trades/{int(trade_id)}")

    def usage(self, recent: int = 0) -> dict:
        """What your account used: requests today against the daily limit and when it starts again, 30 days by day and by
        address, and the errors of the last 7 days with what to do about each (needs an API key).

        Free: the call is not counted on any limit, up to 60 a minute. It answers also when your plan has ended.

        Args:
            recent: also return the last N requests, up to 100.
        """
        return self._get("key/usage", {"recent": recent or None}, premium_only=True)

    # ── Lifecycle ────────────────────────────────────────────────────────

    def close(self) -> None:
        self._client.close()

    def __enter__(self) -> OrcaLayer:
        return self

    def __exit__(self, *exc) -> None:
        self.close()


def _retry_after_seconds(resp: httpx.Response) -> float:
    raw = resp.headers.get("Retry-After", "60")
    try:
        return max(1.0, float(raw))
    except ValueError:
        pass
    # RFC 9110 also allows Retry-After as an HTTP-date; parse it to a delay.
    try:
        dt = parsedate_to_datetime(raw)
    except (TypeError, ValueError):
        dt = None
    if dt is not None:
        if dt.tzinfo is None:
            dt = dt.replace(tzinfo=timezone.utc)
        return max(1.0, (dt - datetime.now(timezone.utc)).total_seconds())
    return 60.0


def _detail(resp: httpx.Response) -> str:
    """What the server said, in its own words: every shape its refusals come in"""
    try:
        body = resp.json()
        inner = body.get("detail")
        if isinstance(inner, list):  # wrong parameters: [{"loc": ["query", "deadline"], "msg": "Field required"}]
            inner = "; ".join(f"{'.'.join(str(x) for x in e['loc'][1:])}: {e['msg']}" for e in inner[:5])
        said = body.get("error") or (inner.get("error") if isinstance(inner, dict) else inner)
        return said if isinstance(said, str) else ""
    except Exception:
        return ""
