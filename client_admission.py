"""Process-local admission gate: one active voice client at a time.

Synthetic fixture tests drive this directly; no network, microphone or model
inference is involved. A client identifies itself in its ``hello`` message;
re-hello from the admitted client is idempotent, and a different client gets a
clear busy reply with the active client's identity so it can wait and retry.
"""
import itertools
import os
import time


def _default_ttl() -> float:
    raw = (os.getenv("PIPECAT_ADMISSION_TTL_S") or "").strip()
    try:
        value = float(raw) if raw else 300.0
    except ValueError:
        return 300.0
    return value if 0 < value < float("inf") else 300.0


class ClientAdmission:
    """Single-event-loop gate: methods never await, so check/set is atomic.

    Do not add blocking locks here; all callers run on the same asyncio loop.
    """

    def __init__(self, *, ttl_s: float | None = None, clock=time.monotonic):
        self._active: str | None = None
        self._ids = itertools.count(1)
        self._clock = clock
        self._ttl_s = _default_ttl() if ttl_s is None else ttl_s
        self._seen_at = 0.0
        self._generation = 0

    @property
    def ping_interval_s(self) -> float:
        return min(10.0, self._ttl_s / 3)

    @property
    def active_client(self) -> str | None:
        return self._active

    @property
    def generation(self) -> int:
        return self._generation

    def admit(self, client: str | None = None, generation: int | None = None) -> tuple[bool, str]:
        """Return ``(admitted, session)``; only the owner can renew a lease."""
        now = self._clock()
        if self._active is not None and now - self._seen_at >= self._ttl_s:
            self._active = None
        name = str(client or "").strip()[:64] or f"client-{next(self._ids)}"
        if self._active is None:
            self._active = name
            self._generation += 1
        elif self._active != name or self._generation != generation:
            return False, self._active
        self._seen_at = now
        return True, name

    def touch(self, client: str, generation: int) -> bool:
        """Renew only the current, unexpired lease."""
        now = self._clock()
        if self._active == client and generation == self._generation and now - self._seen_at < self._ttl_s:
            self._seen_at = now
            return True
        return False

    def release(self, client: str, generation: int) -> bool:
        """Release the active slot only for the matching client generation."""
        if self._active == client and generation == self._generation:
            self._active = None
            return True
        return False
