"""Exception types raised by the OrcaLayer client."""

PRICING_URL = "https://orcalayer.com/pricing"


class OrcaLayerError(Exception):
    """Base class for all OrcaLayer client errors."""


class PremiumRequiredError(OrcaLayerError):
    """A Premium endpoint was called without an API key."""

    def __init__(self, endpoint: str):
        super().__init__(
            f"'{endpoint}' is a Premium endpoint and requires an API key. "
            f"Create one at {PRICING_URL} and pass it as "
            f"OrcaLayer(api_key=\"...\")."
        )
        self.endpoint = endpoint


class AuthenticationError(OrcaLayerError):
    """The API key was rejected, or this request needs one (HTTP 401/403)."""

    def __init__(self, status_code: int, detail: str = "", hint: str = "", *, had_key: bool = True):
        msg = f"API key rejected (HTTP {status_code})." if had_key else f"This request needs a Premium API key (HTTP {status_code})."
        if detail:
            msg += f" Server said: {detail.rstrip('.')}."
        msg += f" Check your key at https://orcalayer.com/settings or get one at {PRICING_URL}." if had_key else f" Get one at {PRICING_URL}."
        if hint:
            msg += f" {hint}"
        super().__init__(msg)
        self.status_code = status_code


class APIError(OrcaLayerError):
    """The API refused the request (400, 404, 410, 422 ...), or its body is not JSON. The message has the server's words."""

    def __init__(self, status_code: int, body: str = "", note: str = "", *, said: str = ""):
        if said:
            msg = f"OrcaLayer API: {said[:400]} (HTTP {status_code})"
        else:
            msg = f"Unexpected OrcaLayer API response (HTTP {status_code})."
            if note:
                msg += f" {note}"
            if body:
                msg += f" Body: {body[:200]}"
        super().__init__(msg)
        self.status_code = status_code
        self.body = body


class WalletComputingError(OrcaLayerError):
    """The wallet's stats are still being computed server-side (HTTP 202).

    Raised after one automatic retry. Poll again after ``retry_after`` seconds.
    """

    def __init__(self, retry_after: float):
        super().__init__(
            f"Wallet stats are still computing server-side; "
            f"retry in {retry_after:.0f}s."
        )
        self.retry_after = retry_after


class RateLimitError(OrcaLayerError):
    """Rate limit still exceeded after all retries (HTTP 429)."""

    def __init__(self, retry_after: float, detail: str = ""):
        msg = f"Rate limit exceeded; retry after {retry_after:.0f}s."
        if detail:
            msg += f" Server said: {detail}"
        super().__init__(msg)
        self.retry_after = retry_after


class ServerError(OrcaLayerError):
    """The API returned an unexpected 5xx response."""

    def __init__(self, status_code: int, detail: str = ""):
        msg = f"OrcaLayer API server error (HTTP {status_code})."
        if detail:
            msg += f" Body: {detail[:200]}"
        super().__init__(msg)
        self.status_code = status_code
