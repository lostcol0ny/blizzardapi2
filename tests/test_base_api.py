"""Tests for BaseApi — auth, URL construction, and token lifecycle.

BaseApi is the security-critical seam: every request flows through its
URL builders and `_make_request`. These tests verify that user-supplied
OAuth tokens are never leaked into URL query strings, that client
credentials are sent via HTTP Basic auth, and that the 401-retry path
only fires for the client-credentials flow (never for user tokens).
"""

from __future__ import annotations

import pytest

from blizzardapi2.api import BaseApi, LocaleApi
from blizzardapi2.types import Locale, Region
from tests.conftest import CLIENT_ID, CLIENT_SECRET, FAKE_TOKEN, prime_token


@pytest.fixture
def api(fake_credentials) -> BaseApi:
    """A fresh BaseApi instance with no token primed."""
    client_id, client_secret = fake_credentials
    return BaseApi(client_id, client_secret)


# ---------------------------------------------------------------------------
# URL construction
# ---------------------------------------------------------------------------


@pytest.mark.parametrize("region", ["us", "eu", "kr", "tw"])
def test_build_api_url_non_cn_regions(api: BaseApi, region: str) -> None:
    """Non-CN regions resolve to `{region}.api.blizzard.com`."""
    url = api._build_api_url("/data/wow/realm/index", region)
    assert url == f"https://{region}.api.blizzard.com/data/wow/realm/index"


def test_build_api_url_cn_uses_gateway(api: BaseApi) -> None:
    """CN region uses the special gateway host with no region subdomain."""
    url = api._build_api_url("/data/wow/realm/index", "cn")
    assert url == "https://gateway.battlenet.com.cn/data/wow/realm/index"


@pytest.mark.parametrize("region", ["us", "eu", "kr", "tw"])
def test_build_oauth_url_non_cn_regions(api: BaseApi, region: str) -> None:
    """Non-CN OAuth always points to the global oauth.battle.net host."""
    url = api._build_oauth_url("/oauth/token", region)
    assert url == "https://oauth.battle.net/oauth/token"


def test_build_oauth_url_cn_uses_china_gateway(api: BaseApi) -> None:
    """CN OAuth uses the China-specific gateway host."""
    url = api._build_oauth_url("/oauth/token", "cn")
    assert url == "https://www.gateway.battlenet.com.cn/oauth/token"


# ---------------------------------------------------------------------------
# Client-credentials token cache
# ---------------------------------------------------------------------------


def test_client_token_fetches_when_missing(api: BaseApi, mock_post) -> None:
    """First call lazily POSTs to /oauth/token."""
    assert api._client_token("us") == FAKE_TOKEN
    assert mock_post.call_count == 1


def test_client_token_noop_when_fresh(api: BaseApi, mock_post) -> None:
    """A fresh cached token must not trigger another POST."""
    prime_token(api)
    api._client_token("us")
    assert mock_post.call_count == 0


def test_client_token_refreshes_within_refresh_buffer(api: BaseApi, mock_post) -> None:
    """A token expiring within TOKEN_REFRESH_BUFFER is fetched again."""
    # Expires in 4 minutes — inside the 5-minute refresh window.
    prime_token(api, token="old", expires_in=4 * 60)
    assert api._client_token("us") == FAKE_TOKEN
    assert mock_post.call_count == 1


def test_client_token_kept_outside_refresh_buffer(api: BaseApi, mock_post) -> None:
    """A token expiring just after the refresh window is still used."""
    prime_token(api, token="old", expires_in=6 * 60)
    assert api._client_token("us") == "old"
    assert mock_post.call_count == 0


# ---------------------------------------------------------------------------
# _get_client_token
# ---------------------------------------------------------------------------


def test_get_client_token_uses_basic_auth_and_grant_type(
    api: BaseApi, mock_post
) -> None:
    """POST must use HTTP Basic with credentials and client_credentials grant."""
    api._get_client_token("us")

    mock_post.assert_called_once()
    call = mock_post.call_args
    # URL is positional arg 0
    assert call.args[0] == "https://oauth.battle.net/oauth/token"
    assert call.kwargs["params"] == {"grant_type": "client_credentials"}
    assert call.kwargs["auth"] == (CLIENT_ID, CLIENT_SECRET)


def test_token_expiry_follows_expires_in(api: BaseApi, mock_post) -> None:
    """expires_in from the token response decides when the token is refetched."""
    mock_post.return_value.json.return_value = {
        "access_token": "short_lived",
        "expires_in": 60,  # inside the 5-minute refresh buffer
    }
    api._client_token("us")
    api._client_token("us")
    assert mock_post.call_count == 2


def test_get_client_token_uses_cn_oauth_url(api: BaseApi, mock_post) -> None:
    """CN region routes through the China gateway host for token POST."""
    api._get_client_token("cn")
    assert (
        mock_post.call_args.args[0]
        == "https://www.gateway.battlenet.com.cn/oauth/token"
    )


# ---------------------------------------------------------------------------
# _make_request — happy path
# ---------------------------------------------------------------------------


def test_make_request_uses_cached_token_in_bearer_header(
    api: BaseApi, mock_get
) -> None:
    """Cached client-credentials token is sent as `Authorization: Bearer ...`."""
    prime_token(api)
    mock_get.return_value.json.return_value = {"ok": True}

    result = api._make_request("https://us.api.blizzard.com/data/wow/realm/index", "us")

    assert result == {"ok": True}
    mock_get.assert_called_once()
    headers = mock_get.call_args.kwargs["headers"]
    assert headers["Authorization"] == f"Bearer {FAKE_TOKEN}"


def test_make_request_passes_query_params_through(api: BaseApi, mock_get) -> None:
    """Non-token query params are forwarded to Session.get untouched."""
    prime_token(api)
    api._make_request(
        "https://us.api.blizzard.com/data/wow/realm/index",
        "us",
        query_params={"locale": "en_US", "namespace": "dynamic-us"},
    )
    assert mock_get.call_args.kwargs["params"] == {
        "locale": "en_US",
        "namespace": "dynamic-us",
    }


# ---------------------------------------------------------------------------
# _make_request — user OAuth token must NEVER hit the URL
# ---------------------------------------------------------------------------


def test_make_request_user_access_token_moves_to_header(
    api: BaseApi, mock_get, mock_post
) -> None:
    """A user-supplied access_token is moved to the Authorization header.

    Critical: it must NOT appear in the URL params, or it would be logged
    by upstream proxies / web server access logs.
    """
    user_token = "user_oauth_token_secret"
    api._make_request(
        "https://us.api.blizzard.com/profile/user/wow",
        "us",
        query_params={"access_token": user_token, "locale": "en_US"},
    )

    call = mock_get.call_args
    # Token went to the header...
    assert call.kwargs["headers"]["Authorization"] == f"Bearer {user_token}"
    # ...and is NOT in the URL params.
    assert "access_token" not in call.kwargs["params"]
    assert call.kwargs["params"] == {"locale": "en_US"}
    # And we did NOT trigger a client-credentials POST for a user-token call.
    assert mock_post.call_count == 0


def test_make_request_user_token_does_not_mutate_caller_dict(
    api: BaseApi, mock_get
) -> None:
    """The popped access_token must not vanish from the caller's dict."""
    caller_params = {"access_token": "user_token", "locale": "en_US"}
    api._make_request(
        "https://us.api.blizzard.com/profile/user/wow", "us", caller_params
    )
    # Caller's dict is preserved (copy() in _make_request).
    assert caller_params == {"access_token": "user_token", "locale": "en_US"}


# ---------------------------------------------------------------------------
# _make_request — 401 retry semantics
# ---------------------------------------------------------------------------


def test_make_request_401_refreshes_and_retries_for_client_credentials(
    api: BaseApi, mock_get, mock_post
) -> None:
    """A 401 on a client-credentials call triggers one refresh + retry."""
    prime_token(api, token="stale_token")

    stale_response = mock_get.return_value
    stale_response.status_code = 401

    fresh_response = type(stale_response)()
    fresh_response.status_code = 200
    fresh_response.json = lambda: {"ok": True}

    mock_get.side_effect = [stale_response, fresh_response]

    # Have the refresh POST return a NEW token so we can assert the retry
    # used it.
    mock_post.return_value.json.return_value = {
        "access_token": "fresh_token",
        "token_type": "bearer",
        "expires_in": 86400,
    }

    result = api._make_request("https://us.api.blizzard.com/data/wow/realm/index", "us")

    assert result == {"ok": True}
    assert mock_get.call_count == 2
    assert mock_post.call_count == 1
    # Retry must use the freshly-fetched token.
    retry_headers = mock_get.call_args_list[1].kwargs["headers"]
    assert retry_headers["Authorization"] == "Bearer fresh_token"


def test_make_request_401_does_not_retry_for_user_token(
    api: BaseApi, mock_get, mock_post
) -> None:
    """User-supplied tokens must NOT trigger an auto-refresh on 401."""
    mock_get.return_value.status_code = 401

    with pytest.raises(Exception):  # raise_for_status -> HTTPError
        # raise_for_status is a MagicMock — make it raise like requests does.
        mock_get.return_value.raise_for_status.side_effect = __import__(
            "requests"
        ).exceptions.HTTPError("401")
        api._make_request(
            "https://us.api.blizzard.com/profile/user/wow",
            "us",
            query_params={"access_token": "expired_user_token"},
        )

    # Exactly one GET, no token refresh POST.
    assert mock_get.call_count == 1
    assert mock_post.call_count == 0


# ---------------------------------------------------------------------------
# get_resource / get_oauth_resource integration
# ---------------------------------------------------------------------------


def test_get_resource_end_to_end(api: BaseApi, mock_get, mock_post) -> None:
    """get_resource builds API URL, fetches token, and issues GET."""
    mock_get.return_value.json.return_value = {"realms": []}

    result = api.get_resource(
        "/data/wow/realm/index",
        Region.EU,
        query_params={"locale": "en_GB"},
    )

    assert result == {"realms": []}
    # Token POST happened once (lazy fetch).
    assert mock_post.call_count == 1
    # GET hit the EU API host.
    assert (
        mock_get.call_args.args[0] == "https://eu.api.blizzard.com/data/wow/realm/index"
    )
    assert mock_get.call_args.kwargs["params"] == {"locale": "en_GB"}
    assert (
        mock_get.call_args.kwargs["headers"]["Authorization"] == f"Bearer {FAKE_TOKEN}"
    )


def test_get_oauth_resource_end_to_end(api: BaseApi, mock_get, mock_post) -> None:
    """get_oauth_resource builds OAuth URL and forwards user token to header."""
    mock_get.return_value.json.return_value = {"id": 42, "battletag": "x#1"}

    result = api.get_oauth_resource(
        "/oauth/userinfo",
        Region.US,
        query_params={"access_token": "user_token"},
    )

    assert result == {"id": 42, "battletag": "x#1"}
    # No client-credentials POST when a user token is supplied.
    assert mock_post.call_count == 0
    # URL is the OAuth host, not the API host.
    assert mock_get.call_args.args[0] == "https://oauth.battle.net/oauth/userinfo"
    # Token in header, NOT in params.
    assert "access_token" not in mock_get.call_args.kwargs["params"]
    assert mock_get.call_args.kwargs["headers"]["Authorization"] == "Bearer user_token"


# ---------------------------------------------------------------------------
# HTTP timeout (issue #39)
# ---------------------------------------------------------------------------


def test_make_request_passes_get_timeout(api: BaseApi, mock_get) -> None:
    """Every API GET must include `timeout=` to prevent indefinite hangs."""
    prime_token(api)
    api._make_request("https://us.api.blizzard.com/data/wow/realm/index", "us")
    assert mock_get.call_args.kwargs.get("timeout") == BaseApi.DEFAULT_GET_TIMEOUT


def test_get_client_token_passes_post_timeout(api: BaseApi, mock_post) -> None:
    """Token POST must include `timeout=`."""
    api._get_client_token("us")
    assert mock_post.call_args.kwargs.get("timeout") == BaseApi.DEFAULT_POST_TIMEOUT


def test_401_retry_get_also_passes_timeout(api: BaseApi, mock_get, mock_post) -> None:
    """The retry GET in the 401-refresh path must also carry a timeout."""
    prime_token(api, token="stale")

    stale = mock_get.return_value
    stale.status_code = 401

    fresh = type(stale)()
    fresh.status_code = 200
    fresh.json = lambda: {"ok": True}

    mock_get.side_effect = [stale, fresh]
    mock_post.return_value.json.return_value = {
        "access_token": "fresh",
        "expires_in": 86400,
    }

    api._make_request("https://us.api.blizzard.com/x", "us")

    assert mock_get.call_count == 2
    assert (
        mock_get.call_args_list[0].kwargs.get("timeout") == BaseApi.DEFAULT_GET_TIMEOUT
    )
    assert (
        mock_get.call_args_list[1].kwargs.get("timeout") == BaseApi.DEFAULT_GET_TIMEOUT
    )


def test_subclass_can_override_default_timeout(mock_get, fake_credentials) -> None:
    """Subclasses override DEFAULT_*_TIMEOUT to customize per-instance."""

    class FastApi(BaseApi):
        DEFAULT_GET_TIMEOUT = 5.0

    client_id, client_secret = fake_credentials
    api = FastApi(client_id, client_secret)
    prime_token(api)
    api._make_request("https://us.api.blizzard.com/x", "us")
    assert mock_get.call_args.kwargs["timeout"] == 5.0


# ---------------------------------------------------------------------------
# Default values execution in get_resource / get_oauth_resource
# ---------------------------------------------------------------------------


@pytest.fixture
def with_defaults_api(fake_credentials) -> LocaleApi:
    """A fresh LocaleApi instance with no token primed."""
    client_id, client_secret = fake_credentials
    return LocaleApi(client_id, client_secret, region=Region.KR, locale=Locale.ES_MX)


def test_get_resource_with_defaults(
    with_defaults_api: LocaleApi, mock_get, mock_post
) -> None:
    """get_resource builds API URL, fetches token, and issues GET using default values."""
    mock_get.return_value.json.return_value = {"realms": []}

    result = with_defaults_api.get_resource("/data/wow/realm/index")

    assert result == {"realms": []}
    # Token POST happened once (lazy fetch).
    assert mock_post.call_count == 1
    # GET hit the KR API host.
    assert (
        mock_get.call_args.args[0] == "https://kr.api.blizzard.com/data/wow/realm/index"
    )
    assert mock_get.call_args.kwargs["params"] == {"locale": "es_MX"}
    assert (
        mock_get.call_args.kwargs["headers"]["Authorization"] == f"Bearer {FAKE_TOKEN}"
    )


def test_get_resource_with_overridden_defaults(
    with_defaults_api: LocaleApi, mock_get, mock_post
) -> None:
    """get_resource builds API URL, fetches token, and issues GET using explicitly provided values."""
    mock_get.return_value.json.return_value = {"realms": []}

    result = with_defaults_api.get_resource(
        "/data/wow/realm/index", region=Region.EU, locale=Locale.EN_GB
    )

    assert result == {"realms": []}
    # Token POST happened once (lazy fetch).
    assert mock_post.call_count == 1
    # GET hit the KR API host.
    assert (
        mock_get.call_args.args[0] == "https://eu.api.blizzard.com/data/wow/realm/index"
    )
    assert mock_get.call_args.kwargs["params"] == {"locale": "en_GB"}
    assert (
        mock_get.call_args.kwargs["headers"]["Authorization"] == f"Bearer {FAKE_TOKEN}"
    )


def test_get_oauth_resource_with_defaults(
    with_defaults_api: LocaleApi, mock_get, mock_post
) -> None:
    """get_oauth_resource builds OAuth URL and forwards user token to header."""
    mock_get.return_value.json.return_value = {"id": 42, "battletag": "x#1"}

    result = with_defaults_api.get_oauth_resource(
        "/oauth/userinfo",
        query_params={"access_token": "user_token"},
    )

    assert result == {"id": 42, "battletag": "x#1"}
    # No client-credentials POST when a user token is supplied.
    assert mock_post.call_count == 0
    # URL is the OAuth host, not the API host.
    assert mock_get.call_args.args[0] == "https://oauth.battle.net/oauth/userinfo"
    # Token in header, NOT in params.
    assert "access_token" not in mock_get.call_args.kwargs["params"]
    assert mock_get.call_args.kwargs["headers"]["Authorization"] == "Bearer user_token"


def test_get_oauth_resource_with_overridden_defaults(
    with_defaults_api: LocaleApi, mock_get, mock_post
) -> None:
    """get_oauth_resource builds OAuth URL and forwards user token to header."""
    mock_get.return_value.json.return_value = {"id": 42, "battletag": "x#1"}

    result = with_defaults_api.get_oauth_resource(
        "/oauth/userinfo",
        Region.CN,
        query_params={"access_token": "user_token"},
    )

    assert result == {"id": 42, "battletag": "x#1"}
    # No client-credentials POST when a user token is supplied.
    assert mock_post.call_count == 0
    # URL is the OAuth host, not the API host.
    assert (
        mock_get.call_args.args[0]
        == "https://www.gateway.battlenet.com.cn/oauth/userinfo"
    )
    # Token in header, NOT in params.
    assert "access_token" not in mock_get.call_args.kwargs["params"]
    assert mock_get.call_args.kwargs["headers"]["Authorization"] == "Bearer user_token"


@pytest.fixture
def without_defaults_api(fake_credentials) -> LocaleApi:
    """A fresh LocaleApi instance with no token primed."""
    client_id, client_secret = fake_credentials
    return LocaleApi(client_id, client_secret)


def test_get_resource_failure_without_default_region(
    without_defaults_api: LocaleApi, mock_get, mock_post
) -> None:
    """get_resource builds API URL, fetches token, and issues GET."""
    with pytest.raises(ValueError, match="Region"):
        without_defaults_api.get_resource("/data/wow/realm/index", locale=Locale.EN_GB)


def test_get_resource_failure_with_invalid_region(
    without_defaults_api: LocaleApi, mock_get, mock_post
) -> None:
    """get_resource builds API URL, fetches token, and issues GET."""
    with pytest.raises(ValueError, match="Region"):
        without_defaults_api.get_resource(
            "/data/wow/realm/index", region="invalid", locale=Locale.EN_GB  # type: ignore
        )


def test_get_resource_failure_without_default_locale(
    without_defaults_api: LocaleApi, mock_get, mock_post
) -> None:
    """get_resource builds API URL, fetches token, and issues GET."""
    with pytest.raises(ValueError, match="Locale"):
        without_defaults_api.get_resource("/data/wow/realm/index", region=Region.CN)


def test_get_resource_failure_with_invalid_locale(
    without_defaults_api: LocaleApi, mock_get, mock_post
) -> None:
    """get_resource builds API URL, fetches token, and issues GET."""
    with pytest.raises(ValueError, match="Locale"):
        without_defaults_api.get_resource(
            "/data/wow/realm/index", region=Region.CN, locale="invalid"  # type: ignore
        )


def test_get_resource_with_locale_in_query_params(
    without_defaults_api: LocaleApi, mock_get, mock_post
) -> None:
    """get_resource builds API URL, fetches token, and issues GET using explicitly provided values."""
    mock_get.return_value.json.return_value = {"realms": []}

    without_defaults_api.get_resource(
        "/data/wow/realm/index", region=Region.EU, query_params={"locale": "my_stuff"}
    )

    assert (
        mock_get.call_args.args[0] == "https://eu.api.blizzard.com/data/wow/realm/index"
    )
    assert mock_get.call_args.kwargs["params"] == {"locale": "my_stuff"}


# ---------------------------------------------------------------------------
# Shared token manager across sub-clients
# ---------------------------------------------------------------------------


def test_blizzard_api_subclients_share_one_token(mock_get, mock_post) -> None:
    """All sub-clients of one BlizzardApi reuse a single client token."""
    from blizzardapi2 import BlizzardApi

    api = BlizzardApi(CLIENT_ID, CLIENT_SECRET, region=Region.US, locale=Locale.EN_US)
    api.wow.game_data.get_achievements_index()
    api.diablo3.community.get_act_index()
    api.hearthstone.game_data.get_card_back("1")
    api.starcraft2.game_data.get_league_data(37, 201, 0, 2)

    assert mock_post.call_count == 1
    managers = {
        id(api.wow.game_data.token_manager),
        id(api.wow.profile.token_manager),
        id(api.diablo3.community.token_manager),
        id(api.diablo3.game_data.token_manager),
        id(api.hearthstone.game_data.token_manager),
        id(api.starcraft2.community.token_manager),
        id(api.starcraft2.game_data.token_manager),
        id(api.battlenet.oauth.token_manager),
    }
    assert managers == {id(api.token_manager)}


def test_separate_clients_do_not_share_tokens(mock_post) -> None:
    """Two BlizzardApi instances (possibly different credentials) keep own caches."""
    a = BaseApi(CLIENT_ID, CLIENT_SECRET)
    b = BaseApi("other_id", "other_secret")
    a._client_token("us")
    b._client_token("us")
    assert mock_post.call_count == 2


# ---------------------------------------------------------------------------
# Per-region token cache
# ---------------------------------------------------------------------------


def _token_per_host(mock_post) -> None:
    """Make the token POST return a token named after its OAuth host."""

    def respond(url, **kwargs):
        response = type(mock_post.return_value)()
        response.json = lambda: {
            "access_token": "cn_token" if "com.cn" in url else "global_token",
            "expires_in": 86400,
        }
        return response

    mock_post.side_effect = respond


def test_cn_token_is_not_sent_to_global_regions(
    api: BaseApi, mock_get, mock_post
) -> None:
    """After a CN call, a US call uses the global token, not the CN one."""
    _token_per_host(mock_post)
    api.get_resource("/x", Region.US)
    api.get_resource("/x", Region.CN)
    api.get_resource("/x", Region.US)
    api.get_resource("/x", Region.EU)

    auth = [c.kwargs["headers"]["Authorization"] for c in mock_get.call_args_list]
    assert auth == [
        "Bearer global_token",
        "Bearer cn_token",
        "Bearer global_token",
        "Bearer global_token",
    ]
    # One token for the global host (shared by us/eu), one for China.
    assert mock_post.call_count == 2


# ---------------------------------------------------------------------------
# Thread safety
# ---------------------------------------------------------------------------


def test_concurrent_requests_fetch_one_token(api: BaseApi, mock_post) -> None:
    """Threads racing on an empty cache trigger exactly one token POST."""
    import threading
    import time

    fetched = mock_post.return_value.json.return_value

    def slow_json():
        time.sleep(0.05)  # widen the race window
        return fetched

    mock_post.return_value.json = slow_json
    barrier = threading.Barrier(8)
    results: list[str] = []

    def worker():
        barrier.wait()
        results.append(api._client_token("us"))

    threads = [threading.Thread(target=worker) for _ in range(8)]
    for t in threads:
        t.start()
    for t in threads:
        t.join()

    assert results == [FAKE_TOKEN] * 8
    assert mock_post.call_count == 1


def test_401_with_already_refreshed_token_does_not_refetch(
    api: BaseApi, mock_post
) -> None:
    """A stale token that another thread already replaced is not refetched."""
    prime_token(api, token="new")
    assert api._client_token("us", stale_token="old") == "new"
    assert mock_post.call_count == 0
    # But the stale token itself is replaced.
    assert api._client_token("us", stale_token="new") == FAKE_TOKEN
    assert mock_post.call_count == 1


# ---------------------------------------------------------------------------
# 429 / 5xx retries on the default session
# ---------------------------------------------------------------------------


@pytest.fixture
def flaky_server():
    """A local HTTP server that answers each GET with the next queued status."""
    import json
    import threading
    from http.server import BaseHTTPRequestHandler, HTTPServer

    statuses: list[int] = []
    hits: list[str] = []

    class Handler(BaseHTTPRequestHandler):
        def do_GET(self):
            hits.append(self.path)
            status = statuses.pop(0) if statuses else 200
            body = json.dumps({"status": status}).encode()
            self.send_response(status)
            self.send_header("Content-Type", "application/json")
            self.send_header("Content-Length", str(len(body)))
            self.end_headers()
            self.wfile.write(body)

        def log_message(self, *args):
            pass

    server = HTTPServer(("127.0.0.1", 0), Handler)
    thread = threading.Thread(target=server.serve_forever, daemon=True)
    thread.start()
    yield f"http://127.0.0.1:{server.server_port}", statuses, hits
    server.shutdown()


@pytest.mark.parametrize("status", [429, 500, 502, 503, 504])
def test_default_session_retries_transient_errors(
    api: BaseApi, flaky_server, mocker, status
) -> None:
    """429 and 5xx responses are retried, with backoff, until success."""
    sleep = mocker.patch("urllib3.util.retry.time.sleep")
    url, statuses, hits = flaky_server
    statuses.extend([status, status])
    prime_token(api)

    assert api._make_request(f"{url}/data", "us") == {"status": 200}
    assert len(hits) == 3
    # Exponential backoff slept before the second retry (first is immediate).
    assert sleep.call_count >= 1


def test_default_session_gives_up_and_raises(api: BaseApi, flaky_server, mocker):
    """After the retry budget, the final 5xx surfaces as requests.HTTPError."""
    import requests

    mocker.patch("urllib3.util.retry.time.sleep")
    url, statuses, hits = flaky_server
    statuses.extend([503] * 10)
    prime_token(api)

    with pytest.raises(requests.HTTPError):
        api._make_request(f"{url}/data", "us")
    assert len(hits) == 4  # 1 attempt + 3 retries


def test_default_session_does_not_retry_404(api: BaseApi, flaky_server, mocker):
    """Client errors other than 429 are not retried."""
    import requests

    mocker.patch("urllib3.util.retry.time.sleep")
    url, statuses, hits = flaky_server
    statuses.append(404)
    prime_token(api)

    with pytest.raises(requests.HTTPError):
        api._make_request(f"{url}/data", "us")
    assert len(hits) == 1


def test_user_session_is_used_unchanged(fake_credentials) -> None:
    """A caller-supplied session is not modified (no adapters mounted)."""
    import requests

    session = requests.Session()
    adapters = dict(session.adapters)
    api = BaseApi(*fake_credentials, session=session)
    assert api.session is session
    assert session.adapters == adapters


# ---------------------------------------------------------------------------
# Missing region
# ---------------------------------------------------------------------------


def test_missing_region_raises_clear_error(api: BaseApi, mock_get, mock_post) -> None:
    """No region and no default gives an actionable ValueError, not Region(None)."""
    with pytest.raises(ValueError, match="No Region given"):
        api.get_resource("/x")
    with pytest.raises(ValueError, match="No Region given"):
        api.get_oauth_resource("/x")
    mock_get.assert_not_called()
    mock_post.assert_not_called()


def test_wow_namespace_never_becomes_none(mock_get, mock_post) -> None:
    """WoW game data and profile calls without a region fail before `static-None`."""
    from blizzardapi2.wow.wow_api import WowApi

    api = WowApi(CLIENT_ID, CLIENT_SECRET, locale=Locale.EN_US)
    with pytest.raises(ValueError, match="No Region given"):
        api.game_data.get_achievements_index()
    with pytest.raises(ValueError, match="No Region given"):
        api.profile.get_account_profile_summary("user_token")
    mock_get.assert_not_called()


# ---------------------------------------------------------------------------
# Region / Locale enums render as their values
# ---------------------------------------------------------------------------


@pytest.mark.parametrize("region", list(Region))
def test_enum_regions_render_as_values_in_urls(api: BaseApi, region: Region) -> None:
    """Enum members produce the same URLs as their bare string values."""
    assert api._build_api_url("/x", region) == api._build_api_url("/x", region.value)
    assert api._build_oauth_url("/x", region) == api._build_oauth_url(
        "/x", region.value
    )
    assert "Region." not in api._build_api_url("/x", region)


def test_enum_values_in_wow_namespace_and_locale(mock_get, mock_post) -> None:
    """WoW namespace and locale params carry plain values, and cn uses the gateway."""
    from blizzardapi2.wow.wow_api import WowApi

    api = WowApi(CLIENT_ID, CLIENT_SECRET)
    api.game_data.get_achievements_index(region=Region.CN, locale=Locale.ZH_CN)
    args, kwargs = mock_get.call_args
    assert args[0].startswith("https://gateway.battlenet.com.cn/")
    assert str(kwargs["params"]["namespace"]) == "static-cn"
    assert str(kwargs["params"]["locale"]) == "zh_CN"


def test_slow_cn_refresh_does_not_block_global_requests(
    api: BaseApi, mock_post
) -> None:
    """A stalled token fetch on one OAuth host leaves other hosts usable."""
    import threading

    prime_token(api, token="global_token")
    release = threading.Event()
    stalled_host = BaseApi.OAUTH_URLS["cn"] + "/oauth/token"

    def stalled_fetch():
        release.wait(5)
        return {"access_token": "cn_token", "expires_in": 86400}

    cn = threading.Thread(
        target=api.token_manager.get_token,
        args=(stalled_host, stalled_fetch, BaseApi.TOKEN_REFRESH_BUFFER),
        kwargs={"stale_token": "global_token"},
    )
    cn.start()
    try:
        result: list[str] = []
        us = threading.Thread(target=lambda: result.append(api._client_token("us")))
        us.start()
        us.join(1)
        assert result == ["global_token"]
    finally:
        release.set()
        cn.join()
