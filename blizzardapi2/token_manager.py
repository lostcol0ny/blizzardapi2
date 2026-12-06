"""Client-credentials token cache shared by the sub-clients of one facade."""

import threading
from datetime import UTC, datetime, timedelta
from typing import Any, Callable, Optional


class TokenManager:
    """Thread-safe cache of client-credentials tokens, keyed by OAuth token URL.

    Blizzard issues tokens per OAuth host: the global host serves us, eu, kr,
    and tw, and China has its own. Keying by token URL gives one token per
    host. Facades pass one manager down to every sub-client, like ``session``,
    so all sub-clients of a ``BlizzardApi`` share their tokens. Share a manager
    only between clients that use the same client credentials.
    """

    def __init__(self) -> None:
        self._lock = threading.Lock()  # guards _locks
        self._locks: dict[str, threading.Lock] = {}
        self._tokens: dict[str, tuple[str, datetime]] = {}

    def get_token(
        self,
        token_url: str,
        fetch: Callable[[], dict[str, Any]],
        refresh_buffer: timedelta,
        *,
        stale_token: Optional[str] = None,
    ) -> str:
        """Return a valid token for ``token_url``, calling ``fetch`` if needed.

        Args:
            token_url: The OAuth token URL; tokens are cached per URL.
            fetch: Fetches a new token response (``access_token``, ``expires_in``).
            refresh_buffer: Refresh tokens expiring within this window.
            stale_token: A token the API rejected. If it is still cached, it is
                replaced; if another thread already replaced it, the newer
                token is returned without fetching again.

        Returns:
            The access token.
        """
        # One lock per OAuth host, held across fetch() so concurrent callers
        # wait for one refresh, while a slow host does not block the others.
        with self._lock:
            lock = self._locks.setdefault(token_url, threading.Lock())
        with lock:
            cached = self._tokens.get(token_url)
            if cached is not None:
                token, expires_at = cached
                fresh = datetime.now(UTC) < expires_at - refresh_buffer
                if fresh and token != stale_token:
                    return token
            token_data = fetch()
            token = token_data["access_token"]
            expires_in = token_data.get("expires_in", 86400)  # Default 24 hours
            expires_at = datetime.now(UTC) + timedelta(seconds=expires_in)
            self._tokens[token_url] = (token, expires_at)
            return token
