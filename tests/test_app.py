"""The app with accounts, used as a browser would.

Requests go in the way API Gateway sends them. DynamoDB is simulated in memory, and a small local
server stands in for Cognito.
"""

import base64
import hashlib
import http.server
import json
import threading
import time
import urllib.parse
from typing import Any

import boto3
import pytest
from moto import mock_aws

from quotes_app import handler

HOST = "example.execute-api.us-east-1.amazonaws.com"
BASE = f"https://{HOST}"
ISSUER = "https://cognito-idp.us-east-1.amazonaws.com/pool"
DAY = 24 * 60 * 60


def parameters(url):
    return dict(urllib.parse.parse_qsl(urllib.parse.urlsplit(url).query))


class Cognito(http.server.ThreadingHTTPServer):
    """Stands in for Cognito. Signs in whoever `claims` describes."""

    def __init__(self):
        super().__init__(("127.0.0.1", 0), CognitoAnswers)
        self.url = f"http://127.0.0.1:{self.server_port}"
        self.claims = {
            "iss": ISSUER,
            "aud": "client",
            "token_use": "id",
            "exp": time.time() + 3600,
            "sub": "ana",
            "email": "Ana@example.com",
            "email_verified": "true",
        }
        self.broken_answer = None
        self.started = {}

    def visit(self, url):
        """Sign in with Google at the address the app sent the browser to."""
        assert url.startswith(f"{self.url}/oauth2/authorize?")
        sent = parameters(url)
        assert sent["identity_provider"] == "Google"
        assert sent["client_id"] == "client"
        assert sent["prompt"] == "select_account"  # Google would reuse the last account otherwise.
        assert sent["code_challenge_method"] == "S256"
        self.started["the-code"] = sent
        return f"/callback?code=the-code&state={sent['state']}"

    def token(self, form):
        sent = self.started.pop(form.get("code"), None)
        if sent is None or form["redirect_uri"] != sent["redirect_uri"]:
            return None
        digest = hashlib.sha256(form["code_verifier"].encode()).digest()
        if base64.urlsafe_b64encode(digest).decode().rstrip("=") != sent["code_challenge"]:
            return None
        claims = base64.urlsafe_b64encode(json.dumps(self.claims).encode()).decode().rstrip("=")
        return json.dumps({"id_token": f"header.{claims}.signature"}).encode()


class CognitoAnswers(http.server.BaseHTTPRequestHandler):
    server: Any

    def do_POST(self):
        body = self.rfile.read(int(self.headers["content-length"])).decode()
        answer = self.server.broken_answer or self.server.token(dict(urllib.parse.parse_qsl(body)))
        self.send_response(200 if answer else 400)
        self.end_headers()
        self.wfile.write(answer or b'{"error": "invalid_grant"}')

    def log_message(self, format, *args):  # noqa: A002
        """Keep the test output clean."""


class Browser:
    """Keeps cookies between requests, as a person's browser does."""

    def __init__(self, cognito):
        self.cognito = cognito
        self.cookies = {}

    def send(self, method, path, headers=None):
        path, _, query = path.partition("?")
        event = {
            "version": "2.0",
            "rawPath": path,
            "rawQueryString": query,
            "headers": {"host": HOST, **(headers or {})},
            "requestContext": {"domainName": HOST, "http": {"method": method, "path": path}},
        }
        # API Gateway leaves these out when there are none.
        if query:
            event["queryStringParameters"] = dict(urllib.parse.parse_qsl(query))
        if self.cookies:
            event["cookies"] = [f"{name}={value}" for name, value in self.cookies.items()]
        response = handler.handle(event, None)
        for cookie in response.get("cookies", []):
            name, _, rest = cookie.partition("=")
            value, _, attributes = rest.partition(";")
            if "Max-Age=0;" in attributes:
                self.cookies.pop(name, None)
            else:
                self.cookies[name] = value
        return response

    def get(self, path="/"):
        return self.send("GET", path)

    def sign_in(self):
        return self.get(self.cognito.visit(self.get("/login")["headers"]["location"]))

    def sign_out(self, origin=BASE):
        return self.send("POST", "/logout", {"origin": origin})

    def is_signed_in(self):
        return "You are signed in" in self.get()["body"]


@pytest.fixture
def cognito():
    with Cognito() as server:
        threading.Thread(target=server.serve_forever, args=[0.01], daemon=True).start()
        yield server
        server.shutdown()


@pytest.fixture
def deploy(monkeypatch, cognito):
    """Start the app with an invite list, as Terraform does."""

    def deploy(*invited):
        monkeypatch.setenv("INVITED_EMAILS", json.dumps(invited))
        handler.connect.cache_clear()

    settings = {
        "AWS_DEFAULT_REGION": "us-east-1",
        "TABLE": "quotes",
        "SIGN_IN_URL": cognito.url,
        "ISSUER": ISSUER,
        "CLIENT_ID": "client",
    }
    for name, value in settings.items():
        monkeypatch.setenv(name, value)
    with mock_aws():
        boto3.client("dynamodb").create_table(
            TableName="quotes",
            AttributeDefinitions=[
                {"AttributeName": name, "AttributeType": "S"} for name in ("PK", "SK")
            ],
            KeySchema=[
                {"AttributeName": "PK", "KeyType": "HASH"},
                {"AttributeName": "SK", "KeyType": "RANGE"},
            ],
            BillingMode="PAY_PER_REQUEST",
        )
        yield deploy
    handler.connect.cache_clear()


@pytest.fixture
def browser(deploy, cognito):
    deploy("ana@example.com", "Bob@example.com")
    return Browser(cognito)


class TestSigningIn:
    def test_a_visitor_is_asked_to_sign_in(self, browser):
        response = browser.get()

        assert response["statusCode"] == 200
        assert "Sign in with Google" in response["body"]

    def test_an_invited_person_sees_who_they_are_signed_in_as(self, browser):
        response = browser.sign_in()

        assert response["statusCode"] == 303
        assert response["headers"]["location"] == "/"
        assert "You are signed in as Ana@example.com" in browser.get()["body"]

    def test_the_invite_list_ignores_upper_and_lower_case(self, browser, cognito):
        cognito.claims |= {"sub": "bob", "email": "bob@EXAMPLE.com"}
        browser.sign_in()

        assert browser.is_signed_in()

    def test_stays_signed_in_for_30_days(self, browser, monkeypatch):
        cookies = browser.sign_in()["cookies"]
        assert any("Max-Age=2592000;" in cookie for cookie in cookies)
        now = time.time()

        monkeypatch.setattr(time, "time", lambda: now + 29 * DAY)
        assert browser.is_signed_in()
        monkeypatch.setattr(time, "time", lambda: now + 31 * DAY)
        assert not browser.is_signed_in()

    def test_cookies_are_kept_from_scripts_and_other_sites(self, browser):
        for cookie in browser.sign_in()["cookies"]:
            assert cookie.startswith("__Host-")
            assert cookie.endswith("Path=/; Secure; HttpOnly; SameSite=Lax")

    def test_a_new_email_address_on_the_same_google_account_is_followed(self, browser, cognito):
        browser.sign_in()
        cognito.claims["email"] = "bob@example.com"
        browser.sign_in()

        assert "You are signed in as bob@example.com" in browser.get()["body"]


class TestTheInviteList:
    def test_someone_who_is_not_invited_is_told_so(self, browser, cognito):
        cognito.claims["email"] = "eve@example.com"
        response = browser.sign_in()

        assert response["statusCode"] == 403
        assert "isn't open to eve@example.com yet" in response["body"]
        assert not browser.is_signed_in()

    def test_someone_who_is_not_invited_can_use_another_account(self, browser, cognito):
        # Cognito remembers the first account, so it has to be signed out before trying again.
        cognito.claims["email"] = "eve@example.com"
        assert '<form method="post" action="/logout">' in browser.sign_in()["body"]

        location = browser.sign_out()["headers"]["location"]

        assert location.startswith(f"{cognito.url}/logout?")

    def test_an_unverified_address_does_not_count(self, browser, cognito):
        cognito.claims["email_verified"] = "false"

        assert browser.sign_in()["statusCode"] == 403
        assert not browser.is_signed_in()

    def test_taking_someone_off_ends_their_access(self, browser, deploy):
        browser.sign_in()
        deploy("bob@example.com")

        assert not browser.is_signed_in()

    def test_an_email_address_is_shown_as_text(self, browser, cognito):
        cognito.claims["email"] = "<b>@example.com"

        assert "&lt;b&gt;@example.com" in browser.sign_in()["body"]


class TestASignInThatFails:
    def assert_offers_another_try(self, browser, response):
        assert response["statusCode"] == 400
        assert '<a class="button" href="/login">Try again</a>' in response["body"]
        assert not browser.is_signed_in()

    def test_when_google_or_cognito_reports_a_problem(self, browser, capsys):
        state = parameters(browser.get("/login")["headers"]["location"])["state"]

        response = browser.get(
            f"/callback?error=bad&error_description=Secret+expired&state={state}"
        )

        self.assert_offers_another_try(browser, response)
        assert "Secret expired" in capsys.readouterr().out  # The owner finds the reason in the log.

    @pytest.mark.parametrize("query", ["", "?code=the-code", "?code=the-code&state=other"])
    def test_when_this_browser_did_not_start_it(self, browser, query):
        self.assert_offers_another_try(browser, browser.get(f"/callback{query}"))
        browser.get("/login")
        self.assert_offers_another_try(browser, browser.get(f"/callback{query}"))

    @pytest.mark.parametrize("answer", [b"{}", b"not json", b'{"id_token": "nonsense"}'])
    def test_when_cognito_answers_with_nonsense(self, browser, cognito, answer):
        cognito.broken_answer = answer

        self.assert_offers_another_try(browser, browser.sign_in())

    @pytest.mark.parametrize(
        "claims",
        [{"iss": "https://other"}, {"aud": "other"}, {"token_use": "access"}, {"exp": 1}],
    )
    def test_when_the_token_is_not_for_this_app(self, browser, cognito, claims):
        cognito.claims |= claims

        self.assert_offers_another_try(browser, browser.sign_in())


class TestSigningOut:
    def test_ends_the_session(self, browser, cognito):
        browser.sign_in()
        copied = dict(browser.cookies)

        location = browser.sign_out()["headers"]["location"]

        assert location.startswith(f"{cognito.url}/logout?")
        assert parameters(location) == {"client_id": "client", "logout_uri": f"{BASE}/"}
        assert not browser.is_signed_in()
        browser.cookies = copied  # Someone who copied the cookie gets nothing from it.
        assert not browser.is_signed_in()

    @pytest.mark.parametrize("origin", ["https://evil.example", "null", ""])
    def test_another_site_cannot_do_it(self, browser, origin):
        browser.sign_in()

        assert browser.sign_out(origin)["statusCode"] == 403
        assert browser.is_signed_in()


def test_unknown_addresses_are_not_found(browser):
    assert browser.get("/nope")["statusCode"] == 404
    assert browser.send("POST", "/nope")["statusCode"] == 404
