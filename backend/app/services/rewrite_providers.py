"""Text providers for Mode R rewrites — one clean interface, so the
model can be swapped later without touching the worker.

Primary: GitHub Models via the repo's built-in ``GITHUB_TOKEN``
(no owner signup, no stored secret). The Actions workflow grants
``models: read``; the token is read from the environment only.
Fallback: Pollinations text (free, no key) — 100 replies/day per
IP, 1 request at a time 45 s apart, replies capped at 1,500 tokens
— so it is only ever a low-volume fallback, never the primary.

Both providers are paced in-process (45 s minimum between calls)
because the free tiers enforce it per IP. A provider that is
rate-limited returns ``ProviderResult(ok=False, retryable=True)``
with the retry-after delay, and the worker moves on to the next
provider / next cycle instead of hammering it.

No provider that needs an API key the owner must create is built
on here: if both routes are down, the job stays pending and the
excerpt stays live — the failure is reported, never faked.
"""

from __future__ import annotations

import json
import time
import urllib.parse
import urllib.request
from dataclasses import dataclass

GITHUB_MODELS_URL = "https://models.github.ai/inference/chat/completions"
POLLINATIONS_TEXT_URL = "https://text.pollinations.ai/"

#: Minimum seconds between two calls to the same free provider.
PACE_SECONDS = 45.0

#: Seconds between in-provider retries of a transient GitHub
#: Models failure (tests set this to 0).
GITHUB_RETRY_DELAY_S = 5.0

#: Process-global Pollinations pace state. The free tier limits
#: 1 request per 45 s PER IP, shared across every worker thread in
#: the process — per-instance pacing would let parallel threads
#: breach it. The lock is held across the pace sleep and the call
#: start, so call starts are always >= 45 s apart.
import threading as _threading

_POLLINATIONS_LOCK = _threading.Lock()
_POLLINATIONS_LAST_CALLED: list[float] = [0.0]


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


class GitHubModelsProvider(TextProvider):
    """GitHub Models (gpt-4o-mini) via the built-in GITHUB_TOKEN."""

    name = "github-models"

    def __init__(self, token: str | None, model: str = "openai/gpt-4o-mini"):
        self.token = token
        self.model = model
        self._last_called: list[float] = [0.0]

    def rewrite(self, prompt: str) -> ProviderResult:
        if not self.token:
            return ProviderResult(ok=False, model=self.name,
                                  error="no GITHUB_TOKEN available")
        # No pacing here: GitHub Models carries no per-IP 45 s
        # limit (that is the Pollinations free tier). Parallel
        # workers may call it concurrently.
        # Retry transient failures in-provider (up to 3 POSTs):
        # GitHub Models sometimes answers 200 with a garbage body
        # (literally "OK") or an empty reply, and those used to
        # fail the whole job at once even though the next call
        # succeeds. Auth/validation errors (400/401/403/404) are
        # NOT retried — they will not self-heal.
        last_error = "no attempt made"
        for attempt in range(3):
            status, payload = _post_json(
                GITHUB_MODELS_URL,
                {"model": self.model,
                 "messages": [
                     {"role": "system",
                      "content": "You are a staff journalist rewriting "
                                 "news in original words. Reply with the "
                                 "article body only."},
                     {"role": "user", "content": prompt}],
                 "max_tokens": 2500, "temperature": 0.7},
                {"Authorization": f"Bearer {self.token}"})
            if status == 0:
                last_error = f"network error: {payload!r}"
            elif status in (429, 402, 500, 502, 503):
                last_error = (f"GitHub Models HTTP {status}: "
                              f"{str(payload)[:200]}")
            elif status != 200:
                return ProviderResult(
                    ok=False, model=self.name,
                    error=f"GitHub Models HTTP {status}: {str(payload)[:200]}")
            else:
                try:
                    text = payload["choices"][0]["message"]["content"].strip()
                except (KeyError, IndexError, TypeError):
                    last_error = ("unexpected response shape: "
                                  f"{str(payload)[:200]}")
                else:
                    if text:
                        return ProviderResult(ok=True, text=text,
                                              model=self.name)
                    last_error = "empty reply"
            if attempt + 1 < 3:
                time.sleep(GITHUB_RETRY_DELAY_S)
        return ProviderResult(ok=False, model=self.name,
                              error=last_error, retryable=True,
                              retry_after_s=30.0)


class PollinationsTextProvider(TextProvider):
    """Pollinations free text API — low-volume fallback only."""

    name = "pollinations-text"

    def __init__(self, model: str = "openai"):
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
            return ProviderResult(
                ok=False, model=self.name,
                error=f"Pollinations text HTTP {status}: {str(payload)[:200]}")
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


def build_providers(token: str | None,
                    model: str = "openai/gpt-4o-mini") -> list[TextProvider]:
    """Provider chain in priority order: GitHub Models first,
    Pollinations text as the low-volume fallback."""
    return [GitHubModelsProvider(token, model),
            PollinationsTextProvider()]
