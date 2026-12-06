"""api.py file."""

from datetime import timedelta
from typing import Any, Optional

import requests

from .endpoint import ApiEndpoint
from .types import Locale, OptionalLocale, OptionalRegion, Region


class BaseApi(ApiEndpoint):
    """Shared API services for Blizzard API clients.

    Provides common functionality for authentication, token management,
    and HTTP requests to Blizzard APIs.
    """

    # Region-specific URL mappings
    OAUTH_URLS = {
        "cn": "https://www.gateway.battlenet.com.cn",
        "default": "https://oauth.battle.net",
    }

    API_URLS = {
        "cn": "https://gateway.battlenet.com.cn",
        "default": "https://{region}.api.blizzard.com",
    }

    TOKEN_REFRESH_BUFFER = timedelta(minutes=5)

    # Per-request timeouts (seconds). Subclass and override either constant
    # to customize. `requests` defaults to no timeout, which lets a hung
    # Blizzard endpoint wedge the caller indefinitely.
    DEFAULT_GET_TIMEOUT = 30.0
    DEFAULT_POST_TIMEOUT = 10.0

    def _get_client_token(self, region: Region | str) -> dict[str, Any]:
        """Fetch an access token using client credentials flow.

        Args:
            region: The region whose OAuth host issues the token (e.g., us, cn).

        Returns:
            The token response from the API.
        """
        url = self._build_oauth_url("/oauth/token", region)
        response = self.session.post(
            url,
            params={"grant_type": "client_credentials"},
            auth=(self.client_id, self._client_secret),
            timeout=self.DEFAULT_POST_TIMEOUT,
        )
        response.raise_for_status()
        return response.json()

    def _client_token(
        self, region: Region | str, stale_token: Optional[str] = None
    ) -> str:
        """Return a valid client credentials token for the region's OAuth host.

        Tokens are cached in the shared ``token_manager``: one for China and
        one for every other region.

        Args:
            region: The region to query (e.g., us, eu, kr, tw, cn).
            stale_token: A token the API rejected with 401, to replace.

        Returns:
            The access token.
        """
        return self.token_manager.get_token(
            self._build_oauth_url("/oauth/token", region),
            lambda: self._get_client_token(region),
            self.TOKEN_REFRESH_BUFFER,
            stale_token=stale_token,
        )

    def _resolve_region(self, region: OptionalRegion) -> Region:
        """Return the given region, or the default region set at instantiation.

        Raises:
            ValueError: If neither is set, or the region is not a valid Region.
        """
        resolved = region or self.region
        if resolved is None:
            raise ValueError(
                "No Region given: pass region=... or set a default region when "
                "creating the client, e.g. BlizzardApi(id, secret, region=Region.US)"
            )
        return Region(resolved)

    def _build_oauth_url(self, resource: str, region: Region | str) -> str:
        """Build URL for OAuth endpoints.

        Args:
            resource: The API resource path.
            region: The region to query (e.g., us, eu, kr, tw, cn).  Defaults to None, in which case the default region provided at instantiation is used.

        Returns:
            The complete OAuth URL.
        """
        base_url = self.OAUTH_URLS.get(region, self.OAUTH_URLS["default"])
        return f"{base_url}{resource}"

    def _build_api_url(self, resource: str, region: str) -> str:
        """Build URL for regular API endpoints.

        Args:
            resource: The API resource path.
            region: The region to query (e.g., us, eu, kr, tw, cn).  Defaults to None, in which case the default region provided at instantiation is used.

        Returns:
            The complete API URL.
        """
        base_url = self.API_URLS.get(
            region, self.API_URLS["default"].format(region=region)
        )
        return f"{base_url}{resource}"

    def _get(self, url: str, params: dict[str, Any], token: str) -> requests.Response:
        """Send an authenticated GET request."""
        return self.session.get(
            url,
            params=params,
            headers={"Authorization": f"Bearer {token}"},
            timeout=self.DEFAULT_GET_TIMEOUT,
        )

    def _make_request(
        self,
        url: str,
        region: str,
        query_params: Optional[dict[str, Any]] = None,
    ) -> dict[str, Any]:
        """Make an authenticated request to the API.

        Args:
            url: The complete URL to request.
            region: The region to query (e.g., us, eu, kr, tw, cn).  Defaults to None, in which case the default region provided at instantiation is used.
            query_params: Optional query parameters.

        Returns:
            The API response as a dictionary.
        """
        # Prepare query parameters
        params = (query_params or {}).copy()

        # Check if user provided their own access token
        user_token = params.pop("access_token", None)

        # Use the user-provided token (for OAuth user endpoints) or a client
        # credentials token
        token = user_token or self._client_token(region)
        response = self._get(url, params, token)

        # Handle 401 errors for client credentials (not user tokens)
        if response.status_code == 401 and not user_token:
            # Token might have expired, refresh and retry
            token = self._client_token(region, stale_token=token)
            response = self._get(url, params, token)

        response.raise_for_status()
        return response.json()

    def get_resource(
        self,
        resource: str,
        region: OptionalRegion = None,
        query_params: Optional[dict[str, Any]] = None,
    ) -> dict[str, Any]:
        """Make a request to a regular API resource.

        Args:
            resource: The API resource path.
            region (Region, optional): the region to query (e.g., Region.US, Region.EU). Defaults to None, in which case the default region provided at instantiation is used.
            query_params: Optional query parameters.

        Returns:
            The API response as a dictionary.
        """
        _region = self._resolve_region(region)
        url = self._build_api_url(resource, _region)
        return self._make_request(url, _region, query_params)

    def get_oauth_resource(
        self,
        resource: str,
        region: OptionalRegion = None,
        query_params: Optional[dict[str, Any]] = None,
    ) -> dict[str, Any]:
        """Make a request to an OAuth API resource.

        Args:
            resource: The API resource path.
            region (Region, optional): the region to query (e.g., Region.US, Region.EU). Defaults to None, in which case the default region provided at instantiation is used.
            query_params: Optional query parameters.

        Returns:
            The API response as a dictionary.
        """
        _region = self._resolve_region(region)
        url = self._build_oauth_url(resource, _region)
        return self._make_request(url, _region, query_params)


class LocaleApi(BaseApi):
    """Locale-aware  API class for Blizzard API clients.

    Extends the base API to handle locale-aware services
    """

    def get_resource(
        self,
        resource: str,
        region: OptionalRegion = None,
        query_params: Optional[dict[str, Any]] = None,
        *,
        locale: OptionalLocale = None,
    ) -> dict[str, Any]:
        """Make a request to a locale-aware API resource.

        Args:
            resource: The API resource path.
            region (Region, optional): the region to query (e.g., Region.US, Region.EU). Defaults to None, in which case the default region provided at instantiation is used.
            query_params: Optional query parameters.
            locale (Locale, optional, keyword-only): the locale to use for the response (e.g., Locale.ES_MX, Locale.DE_DE). Defaults to None, in which case the default locale provided at instantiation is used.

        Returns:
            The API response as a dictionary.
        """
        # Allow the locale in the query_params (if any) to override any other
        # locale provided (explicitly or by default). Copy the dict so we don't
        # mutate the caller's — repeated calls with a shared dict would otherwise
        # accumulate baked-in locale values.
        _query_params = (query_params or {}).copy()
        if _query_params.get("locale") is None:
            _query_params["locale"] = Locale(locale or self.locale)
        return super().get_resource(resource, region=region, query_params=_query_params)
