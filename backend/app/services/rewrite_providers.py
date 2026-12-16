"""Text providers for Mode R rewrites — one clean interface, so the
model can be swapped later without touching the worker.

Primary: GitHub Models via the repo's built-in ``GITHUB_TOKEN``
(no owner signup, no stored secret). The Actions workflow grants
``models: read``; the token is read from the environment only.
Fallback: Pollinations text (free, no key) — 100 replies/day per
IP, 1 request at a time 45 s apart, replies capped at 1,500 tokens
— so it is only ever a low-volume fallback, never the primary.

Transport (2026-12-01, root cause of the 0% GitHub success rate):
``urllib`` systematically gets a plain-text ``200 OK`` body from
the models gateway (0 of 105+ rewrites ever succeeded through it),
while the ``curl`` control in ``.github/workflows/probe-models.yml``
returns a real 200 with JSON — bisected as "curl passes, urllib
fails", transport/headers, not the prompt. So the GitHub provider
calls the ``curl`` binary with exactly the probe's flags
(Authorization, Content-Type, X-GitHub-Api-Version). A garbage
(non-JSON) reply fails FAST — one attempt, no 3x retry burn — and
a per-cycle circuit breaker stops calling GitHub after 3
consecutive failures, so a broken-endpoint episode cannot eat the
whole step budget. GitHub calls are paced (one start per 3 s
across threads) so 50 parallel workers do not burst past the
free-tier per-minute limit.

Both providers are paced in-process (45 s minimum between
Pollinations calls) because the free tiers enforce it per IP. A
provider that is rate-limited returns ``ProviderResult(ok=False,
retryable=True)`` with the retry-after delay, and the worker moves
on to the next provider / next cycle instead of hammering it.

No provider that needs an API key the owner must create is built
on here: if both routes are down, the job stays pending and the
excerpt stays live — the failure is reported, never faked.
"""

from __future__ import annotations

import json
import subprocess
import time
import urllib.parse
import urllib.request
from dataclasses import dataclass

GITHUB_MODELS_URL = "https://models.github.ai/inference/chat/completions"
#: OpenAI-compatible POST endpoint. The root POST
#: (``https://text.pollinations.ai/``) broke upstream 2026-12-15:
#: every model name/alias (``openai``, ``openai-fast``, none) is
#: resolved server-side to ``openai/gpt-6-luna:classic`` and then
#: rejected 400 "Invalid model or alias" — verified live
#: 2026-12-16, root and /v1/chat/completions both 400 while
#: /openai returns 200 chat-completion JSON for the same payload.
POLLINATIONS_TEXT_URL = "https://text.pollinations.ai/openai"

#: Minimum seconds between two calls to the same free provider.
PACE_SECONDS = 45.0

#: Seconds between in-provider retries of a transient GitHub
#: Models failure (tests set this to 0).
GITHUB_RETRY_DELAY_S = 5.0

#: Minimum seconds between GitHub Models call starts, shared
#: across threads (free-tier per-minute limit guard).
GITHUB_PACE_SECONDS = 3.0

#: Consecutive GitHub failures that open the per-cycle circuit
#: breaker (no more GitHub calls this cycle; the fallback takes
#: the jobs). Reset at the start of every rewrite step.
GITHUB_CIRCUIT_TRIP_AFTER = 3

#: Process-global Pollinations pace state. The free tier limits
#: 1 request per 45 s PER IP, shared across every worker thread in
#: the process — per-instance pacing would let parallel threads
#: breach it. The lock is held across the pace sleep and the call
#: start, so call starts are always >= 45 s apart.
import threading as _threading

_POLLINATIONS_LOCK = _threading.Lock()
_POLLINATIONS_LAST_CALLED: list[float] = [0.0]

#: Process-global GitHub Models pace + circuit-breaker state,
#: shared across every worker thread in the process (each job
#: builds its own provider instances, so instance state would
#: never trip). Reset per cycle by
#: :meth:`GitHubModelsProvider.reset_circuit`.
_GITHUB_PACE_LOCK = _threading.Lock()
_GITHUB_PACE_LAST_CALLED: list[float] = [0.0]
_GITHUB_CIRCUIT_LOCK = _threading.Lock()
_GITHUB_CONSECUTIVE_FAILURES = 0
_GITHUB_CIRCUIT_OPEN = False


@dataclass
class ProviderResult:
    ok: bool
    text: str = ""
    model: str = ""
    error: str = ""
    retryable: bool = False
    retry_after_s: float = 0.0


class TextProvider:
    """A rewrite engine: prompt in, rewritten body out."""

    name: str = "base"

    def rewrite(self, prompt: str) -> ProviderResult:
        raise NotImplementedError


def _pace(last_called: list[float]) -> None:
    """Sleep until PACE_SECONDS have passed since the last call."""
    now = time.monotonic()
    wait = PACE_SECONDS - (now - last_called[0])
    if wait > 0:
        time.sleep(wait)
    last_called[0] = time.monotonic()


def _post_json(url: str, payload: dict, headers: dict,
               timeout_s: float = 90.0) -> tuple[int, dict | str]:
    req = urllib.request.Request(
        url, data=json.dumps(payload).encode("utf-8"),
        headers={"Content-Type": "application/json", **headers},
        method="POST")
    try:
        with urllib.request.urlopen(req, timeout=timeout_s) as resp:
            raw = resp.read().decode("utf-8", "replace")
            if not raw:
                return resp.status, {}
            try:
                return resp.status, json.loads(raw)
            except json.JSONDecodeError:
                # A 200 with a non-JSON body (Pollinations text
                # answers plain text on success): hand the raw body
                # back instead of failing the call as a "network
                # error" — the provider decides what it means.
                return resp.status, raw
    except urllib.error.HTTPError as exc:
        raw = exc.read().decode("utf-8", "replace")
        try:
            return exc.code, json.loads(raw) if raw else {}
        except json.JSONDecodeError:
            return exc.code, raw
    except Exception as exc:  # noqa: BLE001 - network errors are data
        return 0, {"error": repr(exc)}


def _curl_post_json(url: str, payload: dict, headers: dict,
                     timeout_s: float = 60.0) -> tuple[int, str, str]:
    """POST JSON with the ``curl`` binary; returns (status, body, error).

    The ``curl`` binary is used (not ``urllib``) because the probe
    workflow proved it returns a real 200 + JSON from the runner
    while ``urllib`` systematically gets a plain-text ``200 OK``
    body from the models gateway. The JSON body goes via stdin
    (``-d @-``) so no prompt text lands in the process arguments.
    ``-w`` appends the HTTP status on its own final line so the
    caller can split it off the body. Returns status 0 with the
    curl stderr text when curl itself fails.
    """
    try:
        proc = subprocess.run(
            ["curl", "-s", "-S", "--max-time", str(int(timeout_s)),
             "-w", "\n%{http_code}", "-X", "POST", url,
             *[arg for kv in headers.items()
               for arg in ("-H", f"{kv[0]}: {kv[1]}")],
             "-d", "@-"],
            input=json.dumps(payload).encode("utf-8"),
            capture_output=True, timeout=timeout_s + 15)
    except Exception as exc:  # noqa: BLE001 - curl spawn/timeout is data
        return 0, "", f"curl error: {exc!r}"
    if proc.returncode != 0:
        err = proc.stderr.decode("utf-8", "replace").strip()
        return 0, "", f"curl exit {proc.returncode}: {err[:200]}"
    out = proc.stdout.decode("utf-8", "replace")
    if "\n" in out:
        body, code_s = out.rsplit("\n", 1)
    else:
        body, code_s = out, ""
    try:
        return int(code_s.strip()), body, ""
    except ValueError:
        return 0, body, "curl: no HTTP status in output"


class GitHubModelsProvider(TextProvider):
    """GitHub Models (gpt-4o-mini) via the built-in GITHUB_TOKEN.

    Calls the ``curl`` binary with exactly the flags the probe
    workflow proved return 200 + JSON from the runner (see
    ``.github/workflows/probe-models.yml``): Authorization,
    Content-Type and X-GitHub-Api-Version. ``urllib`` gets a
    plain-text ``200 OK`` body from this gateway and must never
    be used for it again.
    """

    name = "github-models"

    def __init__(self, token: str | None, model: str = "openai/gpt-4o-mini"):
        self.token = token
        self.model = model
        self._last_called: list[float] = [0.0]

    @classmethod
    def reset_circuit(cls) -> None:
        """Open the circuit breaker fresh (called once per cycle)."""
        global _GITHUB_CONSECUTIVE_FAILURES, _GITHUB_CIRCUIT_OPEN
        with _GITHUB_CIRCUIT_LOCK:
            _GITHUB_CONSECUTIVE_FAILURES = 0
            _GITHUB_CIRCUIT_OPEN = False

    @classmethod
    def _note_failure(cls) -> None:
        global _GITHUB_CONSECUTIVE_FAILURES, _GITHUB_CIRCUIT_OPEN
        with _GITHUB_CIRCUIT_LOCK:
            _GITHUB_CONSECUTIVE_FAILURES += 1
            if (_GITHUB_CONSECUTIVE_FAILURES
                    >= GITHUB_CIRCUIT_TRIP_AFTER):
                _GITHUB_CIRCUIT_OPEN = True

    @classmethod
    def _note_success(cls) -> None:
        global _GITHUB_CONSECUTIVE_FAILURES
        with _GITHUB_CIRCUIT_LOCK:
            _GITHUB_CONSECUTIVE_FAILURES = 0

    @classmethod
    def _circuit_is_open(cls) -> bool:
        with _GITHUB_CIRCUIT_LOCK:
            return _GITHUB_CIRCUIT_OPEN

    def rewrite(self, prompt: str) -> ProviderResult:
        if not self.token:
            return ProviderResult(ok=False, model=self.name,
                                  error="no GITHUB_TOKEN available")
        if self._circuit_is_open():
            # A broken-endpoint episode must not eat the step budget
            # job by job: fail fast and let the fallback take it.
            return ProviderResult(
                ok=False, model=self.name,
                error="github-models circuit open "
                      "(repeated failures this cycle)",
                retryable=True, retry_after_s=30.0)
        # Retry transient failures in-provider (up to 3 POSTs):
        # 429 / 5xx / curl errors. A garbage (non-JSON) 200 body
        # fails FAST on the first attempt — the old code burned 3
        # attempts x 5 s on a systematically broken response shape,
        # and the fallback never got its turn inside the budget.
        # Auth/validation errors (400/401/403/404) are NOT retried.
        last_error = "no attempt made"
        for attempt in range(3):
            with _GITHUB_PACE_LOCK:
                wait = (GITHUB_PACE_SECONDS
                        - (time.monotonic() - _GITHUB_PACE_LAST_CALLED[0]))
                if wait > 0:
                    time.sleep(wait)
                _GITHUB_PACE_LAST_CALLED[0] = time.monotonic()
            status, body, curl_error = _curl_post_json(
                GITHUB_MODELS_URL,
                {"model": self.model,
                 "messages": [
                     {"role": "system",
                      "content": "You are a staff journalist rewriting "
                                 "news in original words. Reply with the "
                                 "article body only."},
                     {"role": "user", "content": prompt}],
                 "max_tokens": 2500, "temperature": 0.7},
                {"Authorization": f"Bearer {self.token}",
                 "Content-Type": "application/json",
                 "X-GitHub-Api-Version": "2022-11-28"})
            if status == 0:
                last_error = f"network error: {curl_error or body[:200]}"
                self._note_failure()
            elif status in (429, 402, 500, 502, 503):
                last_error = (f"GitHub Models HTTP {status}: "
                              f"{body[:200]}")
                self._note_failure()
            elif status != 200:
                return ProviderResult(
                    ok=False, model=self.name,
                    error=f"GitHub Models HTTP {status}: {body[:200]}")
            else:
                try:
                    data = json.loads(body)
                    text = data["choices"][0]["message"]["content"].strip()
                except (ValueError, KeyError, IndexError, TypeError):
                    self._note_failure()
                    return ProviderResult(
                        ok=False, model=self.name,
                        error=("unexpected response shape: "
                               f"{body[:200]}"),
                        retryable=True, retry_after_s=30.0)
                if text:
                    self._note_success()
                    return ProviderResult(ok=True, text=text,
                                          model=self.name)
                last_error = "empty reply"
                self._note_failure()
            if attempt + 1 < 3:
                time.sleep(GITHUB_RETRY_DELAY_S)
        return ProviderResult(ok=False, model=self.name,
                              error=last_error, retryable=True,
                              retry_after_s=30.0)


class PollinationsTextProvider(TextProvider):
    """Pollinations free text API — low-volume fallback only."""

    name = "pollinations-text"

    def __init__(self, model: str = "openai-fast"):
        self.model = model
        self._last_called: list[float] = [0.0]

    def rewrite(self, prompt: str) -> ProviderResult:
        # POST, not GET: a rewrite prompt is ~6,000+ chars, and a
        # GET puts the whole prompt in the URL path — overlong paths
        # 404. The OpenAI-compatible POST body has no length issue.
        # Global pace: the 45 s limit is per IP, not per instance.
        with _POLLINATIONS_LOCK:
            _pace(_POLLINATIONS_LAST_CALLED)
            status, payload = _post_json(
                POLLINATIONS_TEXT_URL,
                {"model": self.model,
                 "messages": [{"role": "user", "content": prompt}]},
                {"User-Agent": "USNews7-Rewriter/1.0 (usnews7.com)"})
        if status == 0:
            return ProviderResult(ok=False, model=self.name,
                                  error=f"network error: {str(payload)[:200]}",
                                  retryable=True, retry_after_s=60.0)
        if status in (429, 402):
            return ProviderResult(
                ok=False, model=self.name,
                error=f"Pollinations text HTTP {status}: {str(payload)[:200]}",
                retryable=True, retry_after_s=60.0)
        if status != 200:
            # 400 "Invalid model or alias: openai/gpt-6-luna:classic"
            # is an intermittent upstream routing failure (the same
            # payload sometimes returns 200), so it is retryable.
            return ProviderResult(
                ok=False, model=self.name,
                error=f"Pollinations text HTTP {status}: {str(payload)[:200]}",
                retryable=(status == 400), retry_after_s=60.0)
        if isinstance(payload, dict):
            try:
                text = payload["choices"][0]["message"]["content"].strip()
            except (KeyError, IndexError, TypeError):
                text = ""
        else:
            text = str(payload).strip()
        if not text:
            return ProviderResult(ok=False, model=self.name,
                                  error="empty reply", retryable=True,
                                  retry_after_s=30.0)
        return ProviderResult(ok=True, text=text, model=self.name)


#: Process-global pace state per anonymous OpenAI-compatible
#: provider name (limits are per IP, shared across worker threads).
_COMPAT_LOCKS: dict[str, _threading.Lock] = {}
_COMPAT_LAST_CALLED: dict[str, list[float]] = {}


class OpenAICompatProvider(TextProvider):
    """Anonymous free OpenAI-compatible chat endpoint (no key).

    Added 2026-12-16 after both previous routes died: GitHub
    Models was retired 2026-07-30 (the gateway now answers a
    plain-text ``OK`` body), and Pollinations Classic resolves
    every model alias server-side to ``openai/gpt-6-luna:classic``
    and rejects it 400 on most calls. OVHcloud AI Endpoints
    document anonymous use at 2 requests/min per IP per model;
    Kilo Gateway serves ``:free``/auto-free models anonymously at
    200 requests/hour per IP. Neither needs an account or key,
    so the zero-budget rule holds. Pace is process-global per
    provider because the limits are per IP.
    """

    def __init__(self, name: str, url: str, model: str,
                 pace_seconds: float):
        self.name = name
        self.url = url
        self.model = model
        self.pace_seconds = pace_seconds
        if name not in _COMPAT_LOCKS:
            _COMPAT_LOCKS[name] = _threading.Lock()
            _COMPAT_LAST_CALLED[name] = [0.0]

    def rewrite(self, prompt: str) -> ProviderResult:
        # Pace call STARTS only; the lock is released before the
        # HTTP call so parallel jobs overlap their generation
        # instead of serialising behind one slow reply (holding
        # it across the call made the 2026-12-16 first cycle run
        # 25 minutes with zero jobs finishing inside budget).
        with _COMPAT_LOCKS[self.name]:
            last = _COMPAT_LAST_CALLED[self.name]
            wait = self.pace_seconds - (time.monotonic() - last[0])
            if wait > 0:
                time.sleep(wait)
            last[0] = time.monotonic()
        status, payload = _post_json(
            self.url,
            {"model": self.model,
             "messages": [
                 {"role": "system",
                  "content": "You are a staff journalist rewriting "
                             "news in original words. Reply with the "
                             "article body only."},
                 {"role": "user", "content": prompt}],
             "max_tokens": 4000, "temperature": 0.7},
            {"User-Agent": "USNews7-Rewriter/1.0 (usnews7.com)"},
            timeout_s=45.0)
        if status == 0:
            return ProviderResult(
                ok=False, model=self.name,
                error=f"network error: {str(payload)[:200]}",
                retryable=True, retry_after_s=60.0)
        if status != 200:
            return ProviderResult(
                ok=False, model=self.name,
                error=f"{self.name} HTTP {status}: {str(payload)[:200]}",
                retryable=status in (402, 408, 429, 500, 502, 503, 504),
                retry_after_s=60.0)
        text = ""
        if isinstance(payload, dict):
            try:
                text = (payload["choices"][0]["message"]["content"]
                        or "").strip()
            except (KeyError, IndexError, TypeError):
                text = ""
        if not text:
            return ProviderResult(ok=False, model=self.name,
                                  error="empty reply", retryable=True,
                                  retry_after_s=30.0)
        return ProviderResult(ok=True, text=text, model=self.name)


class ChainProvider(TextProvider):
    """Try each provider in order until one succeeds.

    For single-provider call sites (opinion writing) that want
    the same failover the rewrite worker gets from the chain.
    """

    name = "chain"

    def __init__(self, providers: list[TextProvider]):
        self.providers = providers

    def rewrite(self, prompt: str) -> ProviderResult:
        errors = []
        for provider in self.providers:
            result = provider.rewrite(prompt)
            if result.ok:
                return result
            errors.append(f"{provider.name}: {result.error}")
        return ProviderResult(ok=False, model=self.name,
                              error=" | ".join(errors),
                              retryable=True, retry_after_s=60.0)


def build_providers(token: str | None = None,
                    model: str = "openai/gpt-4o-mini") -> list[TextProvider]:
    """Provider chain in priority order.

    OVHcloud anonymous (Llama 3.3 70B, 2/min/IP/model, paced
    32 s) -> Kilo Gateway auto-free (200/hour/IP, paced 2 s) ->
    Pollinations text (45 s pace, intermittent upstream 400s).
    GitHub Models is out of the chain: retired 2026-07-30, its
    gateway answers plain ``OK`` and only burned step budget.
    ``token``/``model`` are kept for call-site compatibility.
    """
    # Several models per gateway: OVH anonymous limits are
    # 2/min per IP *per model* and the popular Llama route
    # 429s from shared runner IPs (2026-12-16), while Kilo's
    # auto-free router returned empty replies — specific free
    # models are tried instead. Distinct provider names keep
    # each model's pace clock independent.
    ovh = ("https://oai.endpoints.kepler.ai.cloud.ovh.net"
           "/v1/chat/completions")
    kilo = "https://ai-gateway.kilo.ai/api/v1/chat/completions"
    return [
        OpenAICompatProvider(
            "ovh-mistral", ovh,
            "Mistral-Small-3.2-24B-Instruct-2506", pace_seconds=32.0),
        OpenAICompatProvider(
            "ovh-qwen", ovh, "Qwen3.6-27B", pace_seconds=32.0),
        OpenAICompatProvider(
            "ovh-llama", ovh,
            "Meta-Llama-3_3-70B-Instruct", pace_seconds=32.0),
        OpenAICompatProvider(
            "kilo-glm", kilo, "z-ai/glm-5.3:free", pace_seconds=2.0),
        OpenAICompatProvider(
            "kilo-ember", kilo, "meta/muse-ember-1.1:free",
            pace_seconds=2.0),
        OpenAICompatProvider(
            "kilo-solar", kilo, "upstage/solar-mini-4-5-free",
            pace_seconds=2.0),
        PollinationsTextProvider(),
    ]
