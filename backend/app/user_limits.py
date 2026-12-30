"""Per-user cap on requests that occupy an expensive service while they run."""

from contextlib import contextmanager
from typing import Iterator

from fastapi import HTTPException, status


class ConcurrentLimit:
    """
    At most `limit` of these requests in flight per user; the rest get a 429.

    The rate limiter counts how often a user asks, not how much is running:
    within it, one account could still have dozens of LLM or speech calls open
    at once. In-process, like the other per-user limits: the server is a
    single process by design (see entrypoint.sh).
    """

    def __init__(self, limit: int):
        self.limit = limit
        self._running: dict[str, int] = {}

    @contextmanager
    def slot(self, user_id: str) -> Iterator[None]:
        running = self._running.get(user_id, 0)
        if running >= self.limit:
            raise HTTPException(
                status_code=status.HTTP_429_TOO_MANY_REQUESTS,
                detail="Too many of these requests at once — wait for one to finish",
                headers={"Retry-After": "5"},
            )
        self._running[user_id] = running + 1
        try:
            yield
        finally:
            self._running[user_id] -= 1
            if not self._running[user_id]:
                del self._running[user_id]
