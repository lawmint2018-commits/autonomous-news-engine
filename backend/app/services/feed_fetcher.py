"""HTTP feed fetching for the Autonomous News Engine (Phase 3, spec 7-9).

* One reusable ``httpx.Client`` (connection pooling) per fetcher.
* Per-source timeout, max 5 redirects (followed manually so the
  destination host can be re-checked for SSRF on every hop).
* Conditional requests: a stored ETag / Last-Modified is sent and a 304
  means "not modified" (no body, no items).
* Retries: at most 2 retries, with backoff, on 5xx responses and
  timeouts only. 4xx is never retried — except 429, which is retried
  once, honouring Retry-After (capped at 60 s).
* Honest User-Agent (from settings; identifies the project).

SSRF protection (mandatory): before ANY request — including every
redirect hop — the hostname is resolved with the system resolver and
*every* returned IP is checked. The fetch is refused when any IP is
loopback, private (RFC 1918), link-local (169.254/16, which covers the
cloud-metadata address 169.254.169.254), multicast, reserved or
unspecified. The check happens before the socket is opened, so a
rejected URL is never fetched. A literal IP host is checked directly.
"""

from __future__ import annotations

import ipaddress
import os
import socket
import ssl
import time
from dataclasses import dataclass, field
from urllib.parse import urljoin, urlparse

import httpx

from backend.app.config import Settings, load_settings

MAX_REDIRECTS = 5
MAX_RETRIES = 2
RETRY_AFTER_CAP_S = 60.0

# ---------------------------------------------------------------------------
# Phase 11: global per-run request budget + per-domain pacing
# ---------------------------------------------------------------------------
# * Budget: one logical fetch() call consumes one unit of the
#   process-wide budget (retries inside that call do not consume
#   extra units — the budget bounds *requests the pipeline chose to
#   make*, not the transport's retries). Past the budget a fetch is
#   refused with a ``budget_exceeded`` error and no HTTP request is
#   made. The monitor resets the process budget at the start of
#   every cycle (see feed_monitor), so "per run" means per cycle in
#   production; a caller that needs an isolated budget passes an
#   explicit ``RequestBudget`` to FeedFetcher (tests do this).
# * Pacing: each fetcher instance remembers the last request time
#   per domain and waits until ``min_seconds_between_requests_per_domain``
#   have passed before the next fetch to that domain. The monitor
#   uses ONE fetcher per cycle, so the bound holds across a cycle.
#   One-shot ``fetch_feed`` calls create a fresh fetcher each time
#   and therefore cannot pace across calls — that is a documented
#   limitation, not a silent gap (see the Settings docstring).
# ---------------------------------------------------------------------------

import threading


class RequestBudget:
    """A counted budget of logical fetches (Phase 11).

    Thread-safe: ``try_consume`` atomically checks the count
    against the limit and increments it. Returns True when the
    fetch may proceed, False when the budget is spent.
    """

    def __init__(self, limit: int):
        if limit < 0:
            raise ValueError(f"budget limit {limit} must be >= 0")
        self.limit = limit
        self.count = 0
        self._lock = threading.Lock()

    def try_consume(self) -> bool:
        with self._lock:
            if self.count >= self.limit:
                return False
            self.count += 1
            return True

    def reset(self, limit: int | None = None) -> None:
        """Zero the count (and optionally set a new limit)."""
        with self._lock:
            self.count = 0
            if limit is not None:
                if limit < 0:
                    raise ValueError(f"budget limit {limit} must be >= 0")
                self.limit = limit


_PROCESS_BUDGET: RequestBudget | None = None
_PROCESS_BUDGET_LOCK = threading.Lock()


def get_process_budget(limit: int) -> RequestBudget:
    """The process-wide budget, created lazily with ``limit``.

    A later caller with a different limit does not silently
    re-limit a budget that already has counts against it; the
    limit is only updated while the count is still zero.
    """
    global _PROCESS_BUDGET
    with _PROCESS_BUDGET_LOCK:
        if _PROCESS_BUDGET is None:
            _PROCESS_BUDGET = RequestBudget(limit)
        elif _PROCESS_BUDGET.count == 0 and _PROCESS_BUDGET.limit != limit:
            _PROCESS_BUDGET.limit = limit
        return _PROCESS_BUDGET


def reset_request_budget(limit: int | None = None) -> RequestBudget:
    """Reset the process-wide budget to zero (new limit when given)
    and return it. The monitor calls this at the start of every
    cycle; tests call it to isolate runs."""
    global _PROCESS_BUDGET
    with _PROCESS_BUDGET_LOCK:
        if _PROCESS_BUDGET is None:
            _PROCESS_BUDGET = RequestBudget(
                limit if limit is not None else 500)
        else:
            _PROCESS_BUDGET.reset(limit)
        return _PROCESS_BUDGET

# Hostnames that are never fetched, even if DNS somehow resolves them
# to a public address (defence in depth; the IP check below is the real
# gate, this just fails fast with a clearer error).
BLOCKED_HOSTNAMES = {"localhost", "metadata.google.internal"}


class SSRFBlockedError(ValueError):
    """Raised when a URL is refused by the SSRF check (before fetching)."""


@dataclass
class FetchResult:
    """Outcome of one fetch attempt (success, 304, or failure)."""

    url: str                      # URL actually requested (final hop)
    final_url: str = ""           # URL after redirects (== url if none)
    http_status: int | None = None
    content_type: str | None = None  # Phase 6: response Content-Type
    content: bytes = b""          # empty on 304 / error
    not_modified: bool = False    # True when the server answered 304
    etag: str | None = None
    last_modified: str | None = None
    error: str | None = None      # human-readable failure, None on success
    duration_ms: int = 0
    bytes_received: int = 0
    attempts: int = 1
    redirects: int = 0

    @property
    def ok(self) -> bool:
        return self.error is None and self.http_status == 200


# ---------------------------------------------------------------------------
# SSRF protection
# ---------------------------------------------------------------------------

def _ip_is_forbidden(ip: ipaddress._BaseAddress) -> str | None:
    """Return a reason string when ``ip`` must never be fetched, else None.

    The forbidden set is explicit, not ``ip.is_private``: the stdlib's
    ``is_private`` also covers CGNAT/benchmark ranges (100.64/10,
    198.18/15) that this VM's egress proxy legitimately resolves public
    hosts to, which would block every real feed. The task mandates
    loopback, RFC 1918 private, link-local (incl. cloud metadata) and
    the other non-routable ranges — that is exactly what is checked.
    """
    if ip.is_unspecified:
        return "unspecified address"
    if ip.is_loopback:
        return "loopback address"
    if ip.is_link_local:
        return "link-local address (includes cloud metadata 169.254.169.254)"
    if ip.is_multicast:
        return "multicast address"
    for network in _FORBIDDEN_NETWORKS:
        if ip.version == network.version and ip in network:
            return f"non-routable address ({network})"
    return None


# Non-routable networks that must never be fetched: RFC 1918 private,
# documentation / test nets, software scope, and the IPv6 equivalents.
_FORBIDDEN_NETWORKS = tuple(
    ipaddress.ip_network(net) for net in (
        "0.0.0.0/8",        # "this network"
        "10.0.0.0/8",       # RFC 1918
        "172.16.0.0/12",    # RFC 1918
        "192.168.0.0/16",   # RFC 1918
        "192.0.0.0/24",     # IETF protocol assignments (excl. NAT64)
        "192.0.2.0/24",     # TEST-NET-1 (documentation)
        "198.51.100.0/24",  # TEST-NET-2 (documentation)
        "203.0.113.0/24",   # TEST-NET-3 (documentation)
        "240.0.0.0/4",      # reserved
        "::/128",           # unspecified (v6)
        "fc00::/7",         # unique-local (v6 private)
        "2001:db8::/32",    # documentation (v6)
    )
)


def check_url_safe(url: str) -> None:
    """Raise :class:`SSRFBlockedError` when ``url`` must not be fetched.

    Resolves the hostname and checks EVERY returned IP. Safe to call
    from tests without any network: a public hostname passes (its IPs
    are checked, not fetched).
    """
    parsed = urlparse(url)
    if parsed.scheme not in ("http", "https"):
        raise SSRFBlockedError(
            f"refused scheme {parsed.scheme!r}: only http/https are fetched")
    host = (parsed.hostname or "").lower().rstrip(".")
    if not host:
        raise SSRFBlockedError("refused: URL has no hostname")
    if host in BLOCKED_HOSTNAMES:
        raise SSRFBlockedError(f"refused hostname {host!r}")
    # Literal IP host: check it directly (no DNS needed).
    try:
        ip = ipaddress.ip_address(host)
    except ValueError:
        ip = None
    if ip is not None:
        reason = _ip_is_forbidden(ip)
        if reason:
            raise SSRFBlockedError(
                f"refused host {host}: resolves to forbidden {reason} {ip}")
        return
    # Hostname: resolve and check every address the resolver returns.
    try:
        infos = socket.getaddrinfo(host, None, proto=socket.IPPROTO_TCP)
    except socket.gaierror as exc:
        raise SSRFBlockedError(
            f"refused host {host!r}: DNS resolution failed ({exc})") from exc
    if not infos:
        raise SSRFBlockedError(f"refused host {host!r}: no addresses resolved")
    for info in infos:
        sockaddr = info[4]
        if not sockaddr:
            continue
        try:
            ip = ipaddress.ip_address(sockaddr[0])
        except ValueError:
            continue
        reason = _ip_is_forbidden(ip)
        if reason:
            raise SSRFBlockedError(
                f"refused host {host!r}: resolves to forbidden {reason} {ip}")


# ---------------------------------------------------------------------------
# Fetcher
# ---------------------------------------------------------------------------

class FeedFetcher:
    """Stateful fetcher: owns one pooled httpx client.

    Use as a context manager (``with FeedFetcher(settings) as f: ...``)
    or construct with ``transport=`` in tests (httpx.MockTransport).
    ``allow_private`` exists ONLY for tests against a local stub server;
    production code must never set it.
    """

    def __init__(self, settings: Settings | None = None,
                 transport: httpx.BaseTransport | None = None,
                 allow_private: bool = False,
                 budget: RequestBudget | None = None,
                 clock=None, sleeper=None):
        self.settings = settings or load_settings()
        self.allow_private = allow_private
        # Phase 11: request budget (explicit instance, else the
        # process-wide one) and per-domain pacing state. ``clock``
        # (monotonic seconds) and ``sleeper`` are injectable for
        # tests; they default to time.monotonic / time.sleep.
        self.budget = budget if budget is not None else get_process_budget(
            self.settings.max_requests_per_cycle)
        self._clock = clock or time.monotonic
        self._sleep = sleeper or time.sleep
        self._last_request_at: dict[str, float] = {}
        # NOTE (VM quirk, 2026-11-29): httpx 0.28 crashes parsing this
        # VM's NO_PROXY env var (it contains bracketed IPv6 entries like
        # "[::1]" that its URLPattern cannot parse: InvalidURL on ':1]').
        # So the client is built with trust_env=False and the proxy is
        # wired explicitly instead: one proxied client for public hosts
        # and one direct client for no_proxy hosts (localhost stubs in
        # tests). No proxy credentials are ever logged.
        headers = {
            "User-Agent": self.settings.feed_user_agent,
            "Accept": "application/rss+xml, application/atom+xml, "
                      "application/xml, text/xml, */*;q=0.8",
        }
        proxy_url = (
            os.environ.get("HTTPS_PROXY")
            or os.environ.get("https_proxy")
            or os.environ.get("HTTP_PROXY")
            or os.environ.get("http_proxy")
        )
        ssl_context = _build_ssl_context()
        # An explicitly supplied transport (tests: MockTransport) replaces
        # the network layer entirely, so no proxy is configured for it —
        # httpx would otherwise route requests through the proxy and
        # ignore the transport.
        proxy = proxy_url if transport is None else None
        self._client = httpx.Client(
            transport=transport,
            follow_redirects=False,  # redirects followed manually (SSRF)
            timeout=self.settings.feed_timeout_s,
            headers=headers,
            trust_env=False,
            proxy=proxy,
            verify=ssl_context,
        )
        self._direct_client = httpx.Client(
            transport=transport,
            follow_redirects=False,
            timeout=self.settings.feed_timeout_s,
            headers=headers,
            trust_env=False,
            verify=ssl_context,
        )

    def __enter__(self) -> "FeedFetcher":
        return self

    def __exit__(self, *exc) -> None:
        self.close()

    def close(self) -> None:
        self._client.close()
        self._direct_client.close()

    # -- internals ---------------------------------------------------------

    def _check(self, url: str) -> None:
        if not self.allow_private:
            check_url_safe(url)

    def _pace_domain(self, url: str) -> None:
        """Wait until ``min_seconds_between_requests_per_domain``
        have passed since this fetcher's last request to ``url``'s
        domain (Phase 11). A first request to a domain never waits;
        an interval of 0 disables pacing. Retries inside one
        fetch() call do not re-pace (the wait applies once per
        logical fetch, at its start)."""
        interval = self.settings.min_seconds_between_requests_per_domain
        if interval <= 0:
            return
        domain = (urlparse(url).hostname or "").lower()
        if not domain:
            return
        last = self._last_request_at.get(domain)
        now = self._clock()
        if last is not None:
            wait = last + interval - now
            if wait > 0:
                self._sleep(wait)
                now = self._clock()
        self._last_request_at[domain] = now

    def _single_request(self, url: str, etag: str | None,
                        last_modified: str | None) -> httpx.Response:
        headers: dict[str, str] = {}
        if etag:
            headers["If-None-Match"] = etag
        if last_modified:
            headers["If-Modified-Since"] = last_modified
        host = (urlparse(url).hostname or "").lower()
        client = self._direct_client if _host_is_no_proxy(host) else self._client
        return client.get(url, headers=headers)

    # -- public API ----------------------------------------------------------

    def fetch(self, url: str, etag: str | None = None,
              last_modified: str | None = None) -> FetchResult:
        """Fetch ``url`` with conditional headers, redirect handling and
        bounded retries. Never raises for HTTP/network failures — the
        failure is reported in :attr:`FetchResult.error`. The SSRF
        refusal is also reported there (not raised), so a bad source
        cannot stop a collection cycle; call :func:`check_url_safe`
        directly when a hard refusal is wanted."""
        started = time.monotonic()
        result = FetchResult(url=url, final_url=url)
        # Phase 11 — global per-run budget, checked BEFORE any
        # network, DNS or pacing wait: a spent budget refuses the
        # fetch outright with a clear error, never silently.
        if not self.budget.try_consume():
            result.error = (
                f"budget_exceeded: global per-run request budget "
                f"({self.budget.limit}) spent; refusing fetch of {url}")
            result.duration_ms = int((time.monotonic() - started) * 1000)
            return result
        # Phase 11 — per-domain minimum interval: wait until the
        # configured gap has passed since this fetcher's last
        # request to the same domain.
        self._pace_domain(url)
        try:
            self._check(url)
        except SSRFBlockedError as exc:
            result.error = str(exc)
            result.duration_ms = int((time.monotonic() - started) * 1000)
            return result

        current_url = url
        attempts = 0
        redirects = 0
        while True:
            attempts += 1
            try:
                response = self._single_request(current_url, etag, last_modified)
            except httpx.TimeoutException as exc:
                if attempts <= MAX_RETRIES:
                    time.sleep(self.settings.retry_backoff_s * attempts)
                    continue
                result.error = f"timeout after {attempts} attempt(s): {exc}"
                break
            except httpx.TransportError as exc:
                result.error = f"transport error: {exc}"
                break

            status = response.status_code
            # --- redirects: resolve the next hop, re-check SSRF, follow ---
            if status in (301, 302, 303, 307, 308):
                location = response.headers.get("location")
                if not location:
                    result.http_status = status
                    result.error = f"redirect ({status}) with no Location header"
                    break
                if redirects >= MAX_REDIRECTS:
                    result.http_status = status
                    result.error = (f"too many redirects (>{MAX_REDIRECTS}) "
                                    f"at {current_url}")
                    break
                next_url = urljoin(current_url, location)
                try:
                    self._check(next_url)
                except SSRFBlockedError as exc:
                    result.http_status = status
                    result.error = f"redirect refused by SSRF check: {exc}"
                    break
                current_url = next_url
                redirects += 1
                continue
            # --- 304: not modified, nothing to parse ---
            if status == 304:
                result.http_status = 304
                result.not_modified = True
                result.final_url = current_url
                result.etag = response.headers.get("etag") or etag
                result.last_modified = (
                    response.headers.get("last-modified") or last_modified)
                break
            # --- 429: retry once, honouring Retry-After (capped) ---
            if status == 429 and attempts <= MAX_RETRIES:
                wait = _retry_after_seconds(response)
                time.sleep(min(wait, RETRY_AFTER_CAP_S))
                continue
            # --- 5xx: retry with backoff ---
            if 500 <= status < 600 and attempts <= MAX_RETRIES:
                time.sleep(self.settings.retry_backoff_s * attempts)
                continue
            # --- terminal response (2xx, 3xx handled above, 4xx, 5xx) ---
            result.http_status = status
            result.final_url = current_url
            result.content_type = response.headers.get("content-type")
            result.etag = response.headers.get("etag")
            result.last_modified = response.headers.get("last-modified")
            if status == 200:
                result.content = response.content
                result.bytes_received = len(response.content)
            elif status == 404:
                result.error = "HTTP 404 (feed not found)"
            elif status == 403:
                result.error = "HTTP 403 (forbidden — see Phase 1 §5.6: VM "
                "egress 403s are not evidence a feed is dead)"
            elif 400 <= status < 500:
                result.error = f"HTTP {status} (client error, not retried)"
            else:
                result.error = f"HTTP {status} after {attempts} attempt(s)"
            break

        result.attempts = attempts
        result.redirects = redirects
        result.duration_ms = int((time.monotonic() - started) * 1000)
        return result


def _build_ssl_context() -> ssl.SSLContext:
    """Default verification context, plus this VM's egress-proxy CA when
    present (the proxy MITMs TLS with a self-signed chain; without its
    CA every HTTPS fetch fails certificate verification). On a GitHub
    Actions runner the CA file simply does not exist and the default
    context is used unchanged. Verification is never disabled."""
    context = ssl.create_default_context()
    for candidate in (
        "/usr/local/share/ca-certificates/hatch-egress-ca.crt",
        os.environ.get("ANE_EGRESS_CA"),
    ):
        if candidate and os.path.exists(candidate):
            try:
                context.load_verify_locations(candidate)
            except ssl.SSLError:
                pass
    return context


def _retry_after_seconds(response: httpx.Response) -> float:
    """Seconds to wait after a 429 (Retry-After header, else 5 s)."""
    raw = response.headers.get("retry-after")
    if raw:
        try:
            return max(0.0, float(raw))
        except ValueError:
            pass
    return 5.0


def _host_is_no_proxy(host: str) -> bool:
    """True when ``host`` must bypass the egress proxy: localhost and
    loopback always, plus any entry in the NO_PROXY env var (suffix
    match for domains, exact match for IPs)."""
    if host in ("localhost", "127.0.0.1", "::1"):
        return True
    for entry in os.environ.get("NO_PROXY", "").split(","):
        entry = entry.strip().lower().strip("[]")
        if not entry:
            continue
        if host == entry or host.endswith("." + entry):
            return True
    return False


def fetch_feed(url: str, settings: Settings | None = None,
               etag: str | None = None, last_modified: str | None = None,
               transport: httpx.BaseTransport | None = None,
               allow_private: bool = False,
               budget: RequestBudget | None = None) -> FetchResult:
    """One-shot convenience wrapper: build a fetcher, fetch, close it.

    Note (Phase 11): a fresh fetcher means a fresh per-domain
    pacing table, so one-shot calls do not pace across calls; the
    request budget, however, is process-wide by default, so even
    one-shot calls count against the run's budget unless an
    explicit ``budget`` is passed.
    """
    with FeedFetcher(settings=settings, transport=transport,
                     allow_private=allow_private,
                     budget=budget) as fetcher:
        return fetcher.fetch(url, etag=etag, last_modified=last_modified)
