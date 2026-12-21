#!/usr/bin/env python3
"""Verify the local SAML broker login reaches the control API.

Performs the full browser flow with curl's cookie jar: application login,
SAML IdP login, broker response, and OIDC callback, then calls a
session-protected API endpoint. The SAML IdP is configured by
``scripts/setup-local-saml-broker.sh``; the application stays OIDC-only.

Usage:
    python3 scripts/verify-saml-broker.py .local/keycloak/saml-user-password
"""

from __future__ import annotations

import os
import re
import subprocess
import sys
import tempfile
from html.parser import HTMLParser
from urllib.parse import urlencode

APP_URL = os.environ.get("ORQESTRA_APP_URL", "http://localhost:8080")
KEYCLOAK_URL = os.environ.get("ORQESTRA_KEYCLOAK_URL", "http://localhost:8180")
IDP_ALIAS = os.environ.get("ORQESTRA_SAML_IDP_ALIAS", "saml-idp")


class _Forms(HTMLParser):
    def __init__(self) -> None:
        super().__init__()
        self.forms: list[dict[str, object]] = []
        self._current: dict[str, object] | None = None

    def handle_starttag(self, tag, attrs):
        values = dict(attrs)
        if tag == "form":
            self._current = {
                "action": values.get("action", ""),
                "method": values.get("method", "get").lower(),
                "inputs": {},
            }
            self.forms.append(self._current)
        elif tag == "input" and self._current is not None:
            name = values.get("name")
            if name:
                inputs = self._current["inputs"]
                assert isinstance(inputs, dict)
                inputs[name] = values.get("value", "")


def forms(text: str) -> list[dict[str, object]]:
    parser = _Forms()
    parser.feed(text)
    return parser.forms


def inputs(form: dict[str, object]) -> dict[str, str]:
    value = form["inputs"]
    assert isinstance(value, dict)
    return value


class Curl:
    """Minimal curl-backed browser session with a shared cookie jar."""

    def __init__(self) -> None:
        handle, self._jar = tempfile.mkstemp()
        os.close(handle)

    def close(self) -> None:
        os.unlink(self._jar)

    def _run(self, extra: list[str], url: str, body: bytes | None = None):
        command = [
            "curl", "-s", "-c", self._jar, "-b", self._jar,
            "-w", "\n__CURL__%{http_code} %{url_effective}", *extra, url,
        ]
        result = subprocess.run(
            command, input=body, capture_output=True, check=False
        )
        if result.returncode != 0:
            raise RuntimeError(f"curl failed with {result.returncode}")
        text = result.stdout.decode("utf-8", "replace")
        text, _, marker = text.rpartition("\n__CURL__")
        status, _, effective = marker.partition(" ")
        return int(status), effective, text

    def get(self, url: str):
        return self._run(["-L"], url)

    def post(self, url: str, data: dict[str, str]):
        return self._run(["-L", "--data-binary", "@-"], url, urlencode(data).encode())


def _require(condition: object, message: str) -> None:
    if not condition:
        raise SystemExit(message)


def main(argv: list[str] | None = None) -> int:
    args = sys.argv[1:] if argv is None else argv
    _require(len(args) == 1, "usage: verify-saml-broker.py <saml-user-password-file>")
    with open(args[0], encoding="utf-8") as handle:
        password = handle.read().strip()

    curl = Curl()
    try:
        _, _, page = curl.get(f"{APP_URL}/auth/login")
        match = re.search(rf'href="([^"]*broker/{re.escape(IDP_ALIAS)}/login[^"]*)"', page)
        _require(match is not None, "no broker link on the login page")
        broker_href = match.group(1).replace("&amp;", "&")  # type: ignore[union-attr]
        _, _, page = curl.get(KEYCLOAK_URL + broker_href)

        form = next((f for f in forms(page) if "SAMLRequest" in inputs(f)), None)
        _require(form is not None, "no SAML request form")
        _, _, page = curl.post(str(form["action"]), inputs(form))  # type: ignore[index]

        form = next((f for f in forms(page) if "username" in inputs(f)), None)
        _require(form is not None, "no SAML IdP login form")
        fields = inputs(form)  # type: ignore[arg-type]
        fields.update({"username": "saml-test", "password": password, "credentialId": ""})
        _, _, page = curl.post(str(form["action"]), fields)  # type: ignore[index]

        form = next((f for f in forms(page) if "SAMLResponse" in inputs(f)), None)
        _require(form is not None, "no SAML response form")
        _, _, page = curl.post(str(form["action"]), inputs(form))  # type: ignore[index]

        review = next(
            (
                f
                for f in forms(page)
                if "username" in inputs(f) and "email" in inputs(f)
            ),
            None,
        )
        if review is not None:
            fields = inputs(review)
            fields.update(
                {
                    "username": "saml-broker-test",
                    "email": "saml-broker@example.test",
                    "firstName": "Saml",
                    "lastName": "Broker",
                }
            )
            _, _, page = curl.post(str(review["action"]), fields)

        status, _, _ = curl.get(f"{APP_URL}/api/workflows")
        _require(status == 200, f"session-protected API returned {status}")
        print("SAML broker login reached the control API (HTTP 200).")
        return 0
    finally:
        curl.close()


if __name__ == "__main__":
    raise SystemExit(main())
