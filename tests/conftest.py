"""Shared pytest fixtures for blizzardapi2 tests.

The Blizzard API client is a thin wrapper around `requests`. Tests verify URL
construction, query-parameter shape, and token handling — never live HTTP. All
network is patched at the `requests.Session` boundary.
"""

from __future__ import annotations

from datetime import timedelta
from typing import Any
from unittest.mock import MagicMock

import pytest

CLIENT_ID = "test_client_id"
CLIENT_SECRET = "test_client_secret"
FAKE_TOKEN = "fake_access_token"


@pytest.fixture
def fake_credentials() -> tuple[str, str]:
    """Stable (client_id, client_secret) pair for instantiating API clients."""
    return CLIENT_ID, CLIENT_SECRET


@pytest.fixture
def mock_get(mocker) -> MagicMock:
    """Patch `requests.Session.get` globally with a 200 + empty-dict response.

    Tests typically inspect `mock_get.call_args` to assert URL, params, and
    headers. Override `return_value.json.return_value` per-test for shaped data.
    """
    mock = mocker.patch("requests.Session.get")
    mock.return_value.status_code = 200
    mock.return_value.json.return_value = {}
    return mock


@pytest.fixture
def mock_post(mocker) -> MagicMock:
    """Patch `requests.Session.post` to return a fake OAuth token response.

    BaseApi calls POST only for `/oauth/token` (client-credentials flow).
    """
    mock = mocker.patch("requests.Session.post")
    mock.return_value.status_code = 200
    mock.return_value.json.return_value = {
        "access_token": FAKE_TOKEN,
        "token_type": "bearer",
        "expires_in": 86400,
    }
    return mock


def prime_token(
    api_instance: Any, token: str = FAKE_TOKEN, expires_in: int = 86400
) -> None:
    """Pre-populate an API instance's token manager with a non-expired token.

    Primes every OAuth host (global and China). Lets tests skip the token POST
    when they only care about the GET request.
    """
    from blizzardapi2.api import BaseApi

    for base_url in BaseApi.OAUTH_URLS.values():
        api_instance.token_manager.get_token(
            f"{base_url}/oauth/token",
            lambda: {"access_token": token, "expires_in": expires_in},
            timedelta(0),
        )
