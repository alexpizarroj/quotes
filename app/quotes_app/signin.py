"""Google sign-in through Amazon Cognito, using the OAuth authorization code flow with PKCE."""

import base64
import hashlib
import json
import secrets
import time
import urllib.error
import urllib.parse
import urllib.request
from collections.abc import Callable
from dataclasses import dataclass
from typing import NamedTuple

Fetch = Callable[[urllib.request.Request], bytes]


class SignInError(Exception):
    """Cognito refused the sign-in, or what it returned cannot be trusted."""


class Attempt(NamedTuple):
    """What the browser must bring back to finish a sign-in it started."""

    state: str
    verifier: str


class Person(NamedTuple):
    user: str
    email: str
    email_verified: bool


def fetch(request: urllib.request.Request) -> bytes:
    with urllib.request.urlopen(request, timeout=10) as response:  # noqa: S310 - always Cognito's https URL
        return response.read()


@dataclass(frozen=True)
class SignIn:
    url: str  # The Cognito sign-in domain, such as https://name.auth.us-east-1.amazoncognito.com
    issuer: str
    client_id: str
    fetch: Fetch = fetch

    def start(self, callback: str) -> tuple[str, Attempt]:
        """The page to send the browser to, and what to remember until it returns."""
        attempt = Attempt(secrets.token_urlsafe(32), secrets.token_urlsafe(48))
        challenge = base64.urlsafe_b64encode(hashlib.sha256(attempt.verifier.encode()).digest())
        query = {
            "client_id": self.client_id,
            "response_type": "code",
            "scope": "openid email",
            "identity_provider": "Google",
            "redirect_uri": callback,
            "state": attempt.state,
            "code_challenge": challenge.rstrip(b"=").decode(),
            "code_challenge_method": "S256",
        }
        return f"{self.url}/oauth2/authorize?{urllib.parse.urlencode(query)}", attempt

    def finish(self, code: str, attempt: Attempt, callback: str) -> Person:
        """Exchange the code the browser came back with for who signed in."""
        form = {
            "grant_type": "authorization_code",
            "client_id": self.client_id,
            "code": code,
            "redirect_uri": callback,
            "code_verifier": attempt.verifier,
        }
        request = urllib.request.Request(  # noqa: S310 - always Cognito's https URL
            f"{self.url}/oauth2/token", data=urllib.parse.urlencode(form).encode()
        )
        try:
            claims = _claims(json.loads(self.fetch(request))["id_token"])
        except (urllib.error.URLError, ValueError, KeyError) as error:
            raise SignInError("Cognito did not complete the sign-in") from error
        # The token came straight from Cognito over HTTPS, so its signature needs no check
        # (OpenID Connect Core, 3.1.3.7). It must still be for this app, and current.
        if (
            claims.get("iss") != self.issuer
            or claims.get("aud") != self.client_id
            or claims.get("token_use") != "id"
            or claims.get("exp", 0) < time.time()
        ):
            raise SignInError("the token is not for this app")
        # Cognito sends email_verified as text when it was copied from Google.
        verified = str(claims.get("email_verified")).lower() == "true"
        return Person(claims["sub"], claims.get("email", ""), verified)

    def sign_out_url(self, home: str) -> str:
        query = urllib.parse.urlencode({"client_id": self.client_id, "logout_uri": home})
        return f"{self.url}/logout?{query}"


def _claims(token: str) -> dict:
    payload = token.split(".")[1:2]
    if not payload:
        raise ValueError("not a token")
    return json.loads(base64.urlsafe_b64decode(payload[0] + "=" * (-len(payload[0]) % 4)))
