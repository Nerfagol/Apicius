from __future__ import annotations

import base64
import hashlib
import hmac
import time
import uuid
from dataclasses import dataclass
from urllib.parse import quote


@dataclass(frozen=True)
class OAuth1Credentials:
    consumer_key: str
    consumer_secret: str
    token: str | None = None
    token_secret: str | None = None


def percent_encode(value: object) -> str:
    return quote(str(value), safe="~")


def build_oauth1_header(
    *,
    method: str,
    url: str,
    params: dict[str, object | None],
    credentials: OAuth1Credentials,
    nonce: str | None = None,
    timestamp: str | None = None,
) -> str:
    oauth_params = build_oauth1_params(
        method=method,
        url=url,
        params=params,
        credentials=credentials,
        nonce=nonce,
        timestamp=timestamp,
    )
    encoded_params = ", ".join(
        f'{percent_encode(key)}="{percent_encode(value)}"'
        for key, value in sorted(oauth_params.items())
    )
    return f"OAuth {encoded_params}"


def build_oauth1_params(
    *,
    method: str,
    url: str,
    params: dict[str, object | None],
    credentials: OAuth1Credentials,
    nonce: str | None = None,
    timestamp: str | None = None,
) -> dict[str, str]:
    oauth_params: dict[str, str] = {
        "oauth_consumer_key": credentials.consumer_key,
        "oauth_signature_method": "HMAC-SHA1",
        "oauth_timestamp": timestamp or str(int(time.time())),
        "oauth_nonce": nonce or uuid.uuid4().hex,
        "oauth_version": "1.0",
    }
    if credentials.token:
        oauth_params["oauth_token"] = credentials.token

    signing_params = {
        **{key: value for key, value in params.items() if value is not None},
        **oauth_params,
    }
    normalized_params = _normalize_params(signing_params)
    signature_base = "&".join(
        [
            method.upper(),
            percent_encode(url),
            percent_encode(normalized_params),
        ]
    )
    signing_key = (
        f"{percent_encode(credentials.consumer_secret)}&"
        f"{percent_encode(credentials.token_secret or '')}"
    )
    digest = hmac.new(
        signing_key.encode("utf-8"),
        signature_base.encode("utf-8"),
        hashlib.sha1,
    ).digest()
    oauth_params["oauth_signature"] = base64.b64encode(digest).decode("ascii")
    return oauth_params


def _normalize_params(params: dict[str, object]) -> str:
    encoded_pairs = [
        (percent_encode(key), percent_encode(value))
        for key, value in params.items()
        if value is not None
    ]
    encoded_pairs.sort()
    return "&".join(f"{key}={value}" for key, value in encoded_pairs)
