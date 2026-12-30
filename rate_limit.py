"""Pacing for GGG's character and stash endpoints, driven by its own headers.

GGG describes its limits on every response
(https://www.pathofexile.com/developer/docs, "Rate Limits"):

  X-Rate-Limit-Policy:        name of the policy that covers the request
  X-Rate-Limit-Rules:         which rules apply, e.g. "Account,Ip"
  X-Rate-Limit-{rule}:        max_hits:period_secs:restriction_secs, comma-separated
  X-Rate-Limit-{rule}-State:  current_hits:period_secs:active_restriction_secs
  Retry-After:                seconds to wait, once limited

Requests run at the normal minimum interval while there is room in every
window. When a window is one hit from full, the next request waits for room. A
wait longer than MAX_WAIT raises RateLimitError instead, without sending.
"""
import sys
import time

MAX_WAIT = 60.0        # longest single wait, in seconds, before giving up
_DEFAULT_BLOCK = 60.0  # wait after a 429 that doesn't say how long
_WINDOW_PAD = 1.0      # small allowance for clock differences with the server
_DEFAULT_RULES = ("Ip", "Account", "Client")


class RateLimitError(RuntimeError):
    """GGG asked us to slow down for longer than we are willing to wait."""

    def __init__(self, seconds: float):
        self.retry_after = max(1, round(seconds))
        super().__init__(
            f"GGG rate limit reached. Stopped sending requests; "
            f"try again in about {self.retry_after} seconds."
        )


def _triples(value) -> list[tuple[int, int, int]]:
    """Parse 'a:b:c,a:b:c', ignoring anything malformed."""
    out = []
    for part in (value or "").split(","):
        try:
            a, b, c = (int(x) for x in part.split(":"))
        except ValueError:
            continue
        out.append((a, b, c))
    return out


def _seconds(value) -> float:
    try:
        return max(0.0, float(value))
    except (TypeError, ValueError):
        return 0.0


class _Policy:
    """What we know about one GGG rate limit policy."""

    def __init__(self):
        self.windows: list[tuple[int, int, int]] = []  # (max_hits, hits, period)
        self.observed_at = 0.0
        self.blocked_until = 0.0
        self.sent: list[float] = []  # when our own requests finished

    def ready_at(self, now: float) -> float:
        """Earliest time the next request fits in every window."""
        ready = max(now, self.blocked_until)
        for max_hits, hits, period in self.windows:
            allowed = max(1, max_hits - 1)  # keep one hit spare
            if hits < allowed:
                continue
            must_expire = hits - allowed + 1
            ours = [t for t in self.sent if t > self.observed_at - period]
            # When all the hits are ours we know when each one expires.
            # Otherwise wait out the whole period to be safe.
            if len(ours) >= hits:
                expires = ours[-hits:][must_expire - 1]
            else:
                expires = self.observed_at
            ready = max(ready, expires + period + _WINDOW_PAD)
        return ready


class RateLimiter:
    """Paces requests. `key` names a kind of request, e.g. an endpoint.

    GGG only names the policy in the response, so each key remembers the policy
    it was last given, and keys that share a policy share its limits.
    """

    def __init__(self, min_interval: float):
        self.min_interval = min_interval
        self._last_request = float("-inf")
        self._policy_names: dict[str, str] = {}
        self._policies: dict[str, _Policy] = {}

    def _policy(self, key: str) -> _Policy:
        name = self._policy_names.get(key, key)
        return self._policies.setdefault(name, _Policy())

    def wait(self, key: str) -> None:
        """Sleep until `key` may be requested, or raise RateLimitError."""
        now = time.monotonic()
        limit_wait = self._policy(key).ready_at(now) - now
        if limit_wait > MAX_WAIT:
            raise RateLimitError(limit_wait)
        if limit_wait > 0:
            print(f"[poe-trade] rate limit: waiting {limit_wait:.0f}s ({key})", file=sys.stderr)
        delay = max(limit_wait, self._last_request + self.min_interval - now)
        if delay > 0:
            time.sleep(delay)

    def sent(self, key: str) -> None:
        """Record that a request went out, whether or not it succeeded."""
        self._last_request = time.monotonic()
        self._policy(key).sent.append(self._last_request)

    def update(self, key: str, headers, limited: bool = False) -> None:
        """Learn the current limits from a response. `limited` marks a 429."""
        now = time.monotonic()
        name = headers.get("X-Rate-Limit-Policy")
        if name and name != self._policy_names.get(key, key):
            own = self._policy(key).sent
            self._policy_names[key] = name
            # The request just sent belongs to the policy we now know about.
            if own:
                self._policy(key).sent.append(own.pop())
        policy = self._policy(key)

        rules = [r.strip() for r in (headers.get("X-Rate-Limit-Rules") or "").split(",") if r.strip()]
        windows, active = [], 0
        for rule in rules or _DEFAULT_RULES:
            state = {period: (hits, restricted) for hits, period, restricted
                     in _triples(headers.get(f"X-Rate-Limit-{rule}-State"))}
            for max_hits, period, _ in _triples(headers.get(f"X-Rate-Limit-{rule}")):
                hits, restricted = state.get(period, (0, 0))
                windows.append((max_hits, hits, period))
                active = max(active, restricted)
        if windows:
            policy.windows = windows
            policy.observed_at = now
            longest = max(period for _, _, period in windows)
            policy.sent = [t for t in policy.sent if t > now - longest]

        block = max(active, _seconds(headers.get("Retry-After")) if limited else 0)
        if limited and not block:
            block = _DEFAULT_BLOCK
        if block:
            policy.blocked_until = max(policy.blocked_until, now + block)

    def retry_after(self, key: str) -> float:
        """Seconds until `key` may be requested again."""
        now = time.monotonic()
        return self._policy(key).ready_at(now) - now
