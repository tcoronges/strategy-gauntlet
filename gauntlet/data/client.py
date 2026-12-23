"""Rate-limited Hyperliquid info client using only the standard library.

All processes on a machine share one rate budget through a small locked file.
"""

import contextlib
import fcntl
import http.client
import json
import time
import urllib.error
import urllib.request

from gauntlet.config import VAR, settings

RETRIES = 6
NETWORK_ERRORS = (urllib.error.URLError, TimeoutError, ConnectionError, http.client.HTTPException,
                  json.JSONDecodeError)


class ApiError(RuntimeError):
    pass


def post_json(url: str, body: dict | None, timeout: float = 20.0):
    data = json.dumps(body).encode() if body is not None else None
    request = urllib.request.Request(
        url, data=data, headers={"Content-Type": "application/json", "User-Agent": "Mozilla/5.0"}
    )
    with urllib.request.urlopen(request, timeout=timeout) as response:
        return json.load(response)


class RateBudget:
    """Sliding one-minute weight budget shared between processes."""

    def __init__(self, path=None, limit: int | None = None):
        self.path = path or VAR / "rate_budget.json"
        self.limit = limit or settings()["data"]["weight_per_minute"]
        self.path.parent.mkdir(parents=True, exist_ok=True)

    def _try_take(self, weight: int, reserve: int) -> bool:
        with open(self.path, "a+") as f:
            fcntl.flock(f, fcntl.LOCK_EX)
            f.seek(0)
            try:
                used = json.loads(f.read() or "[]")
            except json.JSONDecodeError:
                used = []
            now = time.time()
            used = [u for u in used if 0 <= now - u[0] < 60]
            if sum(u[1] for u in used) + weight > self.limit - reserve:
                return False
            used.append([now, weight])
            f.seek(0)
            f.truncate()
            f.write(json.dumps(used))
            return True

    def take(self, weight: int, reserve: int = 0) -> None:
        """Block until `weight` fits, leaving `reserve` free for more urgent callers."""
        while not self._try_take(weight, reserve):
            time.sleep(0.5)


class Hyperliquid:
    """`retries` and `timeout` decide how long one failing call can hold up its caller."""

    def __init__(self, reserve: int = 0, budget: RateBudget | None = None,
                 retries: int = RETRIES, timeout: float = 20.0):
        self.url = settings()["data"]["api_url"]
        self.budget = budget or RateBudget()
        self.reserve, self.retries, self.timeout = reserve, retries, timeout

    def call(self, body: dict, weight: int, retries: int | None = None):
        error: Exception | None = None
        retries = retries or self.retries
        for attempt in range(retries):
            last = attempt == retries - 1
            self.budget.take(weight, self.reserve)
            try:
                return post_json(self.url, body, self.timeout)
            except urllib.error.HTTPError as e:
                error = e
                if e.code != 429 and e.code < 500:
                    break
                time.sleep(0 if last else min(60, 5 * 2**attempt))
            except NETWORK_ERRORS as e:
                error = e
                time.sleep(0 if last else min(30, 2**attempt))
        raise ApiError(f"{body.get('type')}: {error}")

    def contexts(self, dex: str = "", retries: int | None = None) -> tuple[list[dict], list[dict]]:
        body = {"type": "metaAndAssetCtxs"}
        if dex:
            body["dex"] = dex
        meta, contexts = self.call(body, 20, retries)
        return meta["universe"], contexts

    def candles(self, coin: str, interval: str, start: int, end: int) -> list[dict]:
        hours = {"1h": 1, "4h": 4, "1d": 24}[interval]
        expected = min(5000, (end - start) / 3_600_000 / hours + 1)
        request = {"coin": coin, "interval": interval, "startTime": start, "endTime": end}
        return self.call({"type": "candleSnapshot", "req": request}, 20 + int(expected / 60) + 1)

    def funding(self, coin: str, start: int, end: int, retries: int | None = None) -> list[dict]:
        """Up to 500 hourly funding records from `start`."""
        expected = min(500, (end - start) / 3_600_000 + 1)
        body = {"type": "fundingHistory", "coin": coin, "startTime": start, "endTime": end}
        return self.call(body, 20 + int(expected / 20) + 1, retries)

    def book(self, coin: str, retries: int = 2) -> dict:
        return self.call({"type": "l2Book", "coin": coin}, 2, retries)


@contextlib.contextmanager
def single_instance(name: str, wait: bool = False):
    """Hold an exclusive lock so two copies of a service cannot run together."""
    VAR.mkdir(parents=True, exist_ok=True)
    with open(VAR / f"{name}.lock", "w") as f:
        try:
            fcntl.flock(f, fcntl.LOCK_EX | (0 if wait else fcntl.LOCK_NB))
        except BlockingIOError as e:
            raise SystemExit(f"{name} is already running") from e
        yield
