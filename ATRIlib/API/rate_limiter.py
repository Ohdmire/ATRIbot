import asyncio
import contextlib
import contextvars
import email.utils
import itertools
import time
from collections import deque
from datetime import datetime, timezone
from typing import Callable, Optional

PRIORITY_HIGH = 0
PRIORITY_NORMAL = 5
PRIORITY_LOW = 10

_request_priority: contextvars.ContextVar[int] = contextvars.ContextVar(
    "osu_api_request_priority",
    default=PRIORITY_NORMAL,
)


def get_current_priority() -> int:
    return _request_priority.get()


@contextlib.contextmanager
def priority_context(priority: int):
    token = _request_priority.set(priority)
    try:
        yield
    finally:
        _request_priority.reset(token)


def parse_retry_after(
    value: Optional[str],
    default: float = 10.0,
    min_wait: float = 2.0,
    max_wait: float = 120.0,
) -> float:
    if value is None:
        wait = default
    else:
        raw = str(value).strip()
        if not raw:
            wait = default
        else:
            try:
                wait = float(raw)
            except (TypeError, ValueError):
                try:
                    dt = email.utils.parsedate_to_datetime(raw)
                    if dt.tzinfo is None:
                        dt = dt.replace(tzinfo=timezone.utc)
                    wait = (dt - datetime.now(timezone.utc)).total_seconds()
                except (TypeError, ValueError, OverflowError):
                    wait = default
    return max(min_wait, min(wait, max_wait))


class SlotLease:
    """Handle returned by AsyncRateLimiter.slot() allowing idempotent refund."""

    def __init__(self, limiter: "AsyncRateLimiter", granted_ts: float):
        self._limiter = limiter
        self._granted_ts = granted_ts
        self._refunded = False

    async def refund(self) -> None:
        if self._refunded:
            return
        self._refunded = True
        await self._limiter.refund(self._granted_ts)


class AsyncRateLimiter:
    """Global async rate limiter combining a rolling window, token bucket, 429 cooldown, and priority queue."""

    def __init__(
        self,
        max_requests: int = 60,
        period: float = 60.0,
        burst: Optional[int] = None,
        max_concurrency: int = 4,
        low_priority_reserve: int = 0,
        clock: Callable[[], float] = time.monotonic,
    ):
        self.max_requests = max(1, int(max_requests))
        self.period = float(period) if period > 0 else 60.0
        default_burst = min(5, self.max_requests) if burst is None else int(burst)
        self.burst = max(1, min(default_burst, self.max_requests))
        self.max_concurrency = max(1, int(max_concurrency))
        self.low_priority_reserve = max(
            0, min(int(low_priority_reserve), self.max_requests - 1)
        )
        self.low_max_concurrency = (
            max(1, min(2, self.max_concurrency - 1))
            if self.max_concurrency > 1
            else 1
        )
        self._clock = clock

        self._refill_rate = self.max_requests / self.period
        self._tokens = float(self.burst)
        self._last_refill = self._clock()
        self._timestamps: deque[float] = deque()
        self._cooldown_until = 0.0
        self._seq = itertools.count()
        self._waiting: set[tuple[int, int]] = set()

        self._loop: Optional[asyncio.AbstractEventLoop] = None
        self._cond: Optional[asyncio.Condition] = None
        self._semaphore: Optional[asyncio.Semaphore] = None
        self._low_semaphore: Optional[asyncio.Semaphore] = None

    def _ensure_loop_primitives(self) -> None:
        loop = asyncio.get_running_loop()
        if self._loop is not loop:
            self._loop = loop
            self._cond = asyncio.Condition()
            self._semaphore = asyncio.Semaphore(self.max_concurrency)
            self._low_semaphore = (
                asyncio.Semaphore(self.low_max_concurrency)
                if self.max_concurrency > 1
                else None
            )
            self._waiting = set()

    def _prune_and_refill_locked(self, now: float) -> None:
        cutoff = now - self.period
        while self._timestamps and self._timestamps[0] <= cutoff:
            self._timestamps.popleft()
        elapsed = max(0.0, now - self._last_refill)
        if elapsed > 0.0:
            self._tokens = min(
                float(self.burst),
                self._tokens + elapsed * self._refill_rate,
            )
            self._last_refill = now

    def _compute_wait_locked(
        self, now: float, priority: int = PRIORITY_NORMAL
    ) -> float:
        self._prune_and_refill_locked(now)
        wait_cooldown = max(0.0, self._cooldown_until - now)
        if priority >= PRIORITY_LOW and self.low_priority_reserve > 0:
            window_limit = max(1, self.max_requests - self.low_priority_reserve)
            token_threshold = float(self.burst)
        else:
            window_limit = self.max_requests
            token_threshold = 1.0
        if len(self._timestamps) >= window_limit:
            wait_window = max(0.0, self._timestamps[0] + self.period - now)
        else:
            wait_window = 0.0
        if self._tokens < token_threshold:
            wait_token = (token_threshold - self._tokens) / self._refill_rate
        else:
            wait_token = 0.0
        return max(wait_cooldown, wait_window, wait_token)

    def _record_grant_locked(self, now: float) -> None:
        self._prune_and_refill_locked(now)
        self._timestamps.append(now)
        self._tokens = max(0.0, self._tokens - 1.0)

    async def acquire(self, priority: Optional[int] = None) -> float:
        self._ensure_loop_primitives()
        assert self._cond is not None
        prio = get_current_priority() if priority is None else int(priority)
        token_id = (prio, next(self._seq))

        async with self._cond:
            self._waiting.add(token_id)
            self._cond.notify_all()
            try:
                while True:
                    if token_id != min(self._waiting):
                        await self._cond.wait()
                        continue
                    wait_sec = self._compute_wait_locked(self._clock(), priority=prio)
                    if wait_sec <= 0.0:
                        granted_ts = self._clock()
                        self._record_grant_locked(granted_ts)
                        self._waiting.discard(token_id)
                        self._cond.notify_all()
                        return granted_ts
                    try:
                        await asyncio.wait_for(
                            self._cond.wait(),
                            timeout=max(wait_sec, 0.001),
                        )
                    except asyncio.TimeoutError:
                        pass
            finally:
                if token_id in self._waiting:
                    self._waiting.discard(token_id)
                    self._cond.notify_all()

    async def refund(self, granted_ts: Optional[float] = None) -> None:
        self._ensure_loop_primitives()
        assert self._cond is not None
        async with self._cond:
            now = self._clock()
            self._prune_and_refill_locked(now)
            if granted_ts is not None:
                # Remove the most recent matching timestamp if still inside the window
                for idx in range(len(self._timestamps) - 1, -1, -1):
                    if self._timestamps[idx] == granted_ts:
                        del self._timestamps[idx]
                        break
            elif self._timestamps:
                self._timestamps.pop()
            if now >= self._cooldown_until:
                self._tokens = min(float(self.burst), self._tokens + 1.0)
            self._cond.notify_all()

    @contextlib.asynccontextmanager
    async def slot(self, priority: Optional[int] = None):
        self._ensure_loop_primitives()
        assert self._semaphore is not None
        prio = get_current_priority() if priority is None else int(priority)
        if prio >= PRIORITY_LOW and self._low_semaphore is not None:
            async with self._low_semaphore:
                granted_ts = await self.acquire(priority=prio)
                async with self._semaphore:
                    yield SlotLease(self, granted_ts)
        else:
            granted_ts = await self.acquire(priority=prio)
            async with self._semaphore:
                yield SlotLease(self, granted_ts)

    async def penalize(self, retry_after: float) -> None:
        self._ensure_loop_primitives()
        assert self._cond is not None
        async with self._cond:
            now = self._clock()
            self._cooldown_until = max(self._cooldown_until, now + max(0.0, retry_after))
            self._tokens = 0.0
            self._last_refill = now
            self._cond.notify_all()

    def get_stats(self) -> dict:
        now = self._clock()
        self._prune_and_refill_locked(now)
        recent = len(self._timestamps)
        return {
            "max_requests": self.max_requests,
            "period": self.period,
            "burst": self.burst,
            "max_concurrency": self.max_concurrency,
            "low_priority_reserve": self.low_priority_reserve,
            "low_max_concurrency": self.low_max_concurrency,
            "recent_requests": recent,
            "remaining_in_window": max(0, self.max_requests - recent),
            "cooldown_remaining": max(0.0, self._cooldown_until - now),
            "waiting_count": len(self._waiting),
        }
