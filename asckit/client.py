"""Minimal App Store Connect API client.

Credentials come from environment variables so the private key never ends up
in argv, shell history or process listings:

    ASC_KEY_PATH   path to the AuthKey_XXXXXXXXXX.p8 file
    ASC_KEY_ID     key ID shown next to the key in App Store Connect
    ASC_ISSUER_ID  issuer ID shown above the key list
"""

import json
import os
import re
import sys
import time

import jwt
import requests

BASE = "https://api.appstoreconnect.apple.com"
API = BASE + "/v1"
TOKEN_LIFETIME = 1100  # seconds; Apple allows at most 20 minutes

REQUIRED_ENV = ("ASC_KEY_PATH", "ASC_KEY_ID", "ASC_ISSUER_ID")

_token_cache = {"value": None, "exp": 0}


class ConfigError(SystemExit):
    pass


def check_config():
    """Fail early with a readable message if credentials are not configured."""
    missing = [name for name in REQUIRED_ENV if not os.environ.get(name)]
    if missing:
        raise ConfigError(
            "missing environment variable(s): " + ", ".join(missing)
            + "\nsee config.example.env")
    if not os.path.isfile(os.environ["ASC_KEY_PATH"]):
        raise ConfigError("ASC_KEY_PATH does not point to a file")


def _token():
    now = int(time.time())
    if _token_cache["value"] and _token_cache["exp"] - 30 > now:
        return _token_cache["value"]
    check_config()
    with open(os.environ["ASC_KEY_PATH"], "rb") as f:
        key = f.read()
    tok = jwt.encode(
        {"iss": os.environ["ASC_ISSUER_ID"], "iat": now,
         "exp": now + TOKEN_LIFETIME, "aud": "appstoreconnect-v1"},
        key, algorithm="ES256",
        headers={"alg": "ES256", "kid": os.environ["ASC_KEY_ID"], "typ": "JWT"})
    _token_cache.update(value=tok, exp=now + TOKEN_LIFETIME)
    return tok


def headers():
    return {"Authorization": f"Bearer {_token()}", "Accept": "application/json"}


def request(method, url, body=None, params=None):
    """Send one API request. Returns (status_code, parsed_json_or_text)."""
    hdr = headers()
    if body is not None:
        hdr["Content-Type"] = "application/json"
    if not url.startswith("http"):
        url = (BASE if url.startswith(("/v1/", "/v2/")) else API) + url
    r = requests.request(method, url, headers=hdr, params=params, timeout=30,
                         data=json.dumps(body) if body is not None else None)
    if r.text and r.status_code < 400:
        return r.status_code, r.json()
    return r.status_code, r.text


def get(url, params=None):
    """GET that raises on HTTP errors and returns parsed JSON."""
    code, body = request("GET", url, params=params)
    if code >= 400:
        raise RuntimeError(f"GET {url} -> HTTP {code}: {redact(body)[:400]}")
    return body if isinstance(body, dict) else {}


def get_all(url, params=None):
    """Follow `links.next` and return every item of a collection."""
    items, included = [], []
    page = get(url, params=params)
    while True:
        items.extend(page.get("data", []))
        included.extend(page.get("included", []))
        nxt = page.get("links", {}).get("next")
        if not nxt:
            return {"data": items, "included": included}
        page = get(nxt)


def redact(text):
    """Strip anything that looks like a bearer token from an error message."""
    text = text if isinstance(text, str) else json.dumps(text)
    text = re.sub(r"(?i)\bBearer\s+\S+", "Bearer [removed]", text)
    return re.sub(r"\beyJ[\w-]*\.[\w-]+\.[\w-]+", "[removed]", text)


def error_detail(body):
    """Return Apple's error list (including associatedErrors) as compact text."""
    try:
        payload = json.loads(body) if isinstance(body, str) else body
        return redact(json.dumps(payload.get("errors", payload), indent=2))
    except (ValueError, AttributeError):
        return redact(str(body))[:2000]


def warn(msg):
    sys.stderr.write(msg.rstrip() + "\n")
