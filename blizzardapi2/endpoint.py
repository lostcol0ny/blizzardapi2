"""endpoint.py file."""

from typing import Optional

import requests
from requests.adapters import HTTPAdapter
from urllib3.util.retry import Retry

from .token_manager import TokenManager
from .types import OptionalLocale, OptionalRegion

# Statuses retried with exponential backoff on the default session. 429 also
# honors the Retry-After header.
RETRY_STATUSES = (429, 500, 502, 503, 504)


def default_session() -> requests.Session:
    """Create a session that retries rate-limited and 5xx responses.

    After the last retry the final response is returned as is, so callers
    still see a ``requests.HTTPError`` from ``raise_for_status``.
    """
    retry = Retry(
        total=3,
        backoff_factor=0.5,
        status_forcelist=RETRY_STATUSES,
        # The token POST is safe to repeat.
        allowed_methods=frozenset({"GET", "POST"}),
        raise_on_status=False,
    )
    adapter = HTTPAdapter(max_retries=retry)
    session = requests.Session()
    session.mount("https://", adapter)
    session.mount("http://", adapter)
    return session


class ApiEndpoint:
    """Base endpoint.

    This class provides access to a set of Blizzard game APIs through a unified
    interface. It organizes access to individual game APIs through their
    respective components.

    Attributes:
        client_id (str): The Blizzard API client ID.
        client_secret (str): The Blizzard API client secret.
        region (Region, optional): A default region to use for requests.
        locale (Locale, optional): A default locale to use for requests.
        session (requests.Session, optional): A session object for making HTTP requests.
            Defaults to a session that retries 429 and 5xx responses.
        token_manager (TokenManager, optional): A client-credentials token cache to
            share with other clients that use the same credentials.
    """

    def __init__(
        self,
        client_id: str,
        client_secret: str,
        *,
        region: OptionalRegion = None,
        locale: OptionalLocale = None,
        session: Optional[requests.Session] = None,
        token_manager: Optional[TokenManager] = None,
    ) -> None:
        """Initialize the API endpoint.

        Args:
            client_id: The Blizzard API client ID.
            client_secret: The Blizzard API client secret.
            region (Region or str, optional): A default region to use for requests.
        """
        self._client_id = client_id
        self._client_secret = client_secret
        self._region = region
        self._locale = locale
        self._session = session if session is not None else default_session()
        self._token_manager = (
            token_manager if token_manager is not None else TokenManager()
        )
        self.extend_endpoint()

    def extend_endpoint(self) -> None:
        """Add endpoints

        This method allows instances of this end-point to add subfunctions
        """
        pass

    @property
    def client_id(self) -> str:
        """Get the client ID.

        Returns:
            str: The Blizzard API client ID.
        """
        return self._client_id

    @property
    def client_secret(self) -> str:
        """Get the client secret.

        Returns:
            str: The Blizzard API client secret.
        """
        return self._client_secret

    @property
    def region(self) -> OptionalRegion:
        """Get the default region

        Returns:
            OptionalRegion: the default region used for queries or None if no default was provided
        """
        return self._region

    @property
    def locale(self) -> OptionalLocale:
        """Get the default locale

        Returns:
            OptionalLocale: the default locale used for queries or None if no default was provided
        """
        return self._locale

    @property
    def session(self) -> requests.Session:
        """Get the HTTP session

        Returns:
            requests.Session: The session object for making HTTP requests
        """
        return self._session

    @property
    def token_manager(self) -> TokenManager:
        """Get the client-credentials token cache

        Returns:
            TokenManager: The token cache shared with this client's sub-clients
        """
        return self._token_manager
