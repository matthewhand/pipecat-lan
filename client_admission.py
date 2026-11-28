"""Process-local admission gate: one active voice client at a time.

Synthetic fixture tests drive this directly; no network, microphone or model
inference is involved. A client identifies itself in its ``hello`` message;
re-hello from the admitted client is idempotent, and a different client gets a
clear busy reply with the active client's identity so it can wait and retry.
"""
import itertools


class ClientAdmission:
    """Single-event-loop gate: methods never await, so check/set is atomic.

    Do not add blocking locks here; all callers run on the same asyncio loop.
    """

    def __init__(self):
        self._active: str | None = None
        self._ids = itertools.count(1)

    @property
    def active_client(self) -> str | None:
        return self._active

    def admit(self, client: str | None = None) -> tuple[bool, str]:
        """Return ``(admitted, session)`` for this client identity."""
        name = str(client or "").strip()[:64] or f"client-{next(self._ids)}"
        if self._active is None or self._active == name:
            self._active = name
            return True, name
        return False, self._active

    def release(self, client: str) -> bool:
        """Release the active slot if it belongs to ``client``."""
        if self._active == client:
            self._active = None
            return True
        return False
