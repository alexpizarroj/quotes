"""The app with accounts, driven by the events Lambda sends, on an in-memory DynamoDB."""

import base64
import http.server
import json
import threading
import time
import urllib.error
import urllib.parse
import urllib.request

import boto3
import pytest
from moto import mock_aws

from quotes_app import handler, store, web
from quotes_app.signin import Attempt, SignIn, SignInError, fetch
from quotes_app.store import Store

HOST = "example.execute-api.us-east-1.amazonaws.com"
BASE = f"https://{HOST}"
SIGN_IN_URL = "https://quotes.auth.us-east-1.amazoncognito.com"
ISSUER = "https://cognito-idp.us-east-1.amazonaws.com/pool"


class Cognito:
    """Stands in for Cognito's token endpoint."""

    def __init__(self):
        self.claims = {
            "iss": ISSUER,
            "aud": "client",
            "token_use": "id",
            "exp": time.time() + 3600,
            "sub": "ana",
            "email": "Ana@example.com",
            "email_verified": "true",
        }
        self.error = None
        self.request = {}

    def __call__(self, request):
        assert request.full_url == f"{SIGN_IN_URL}/oauth2/token"
        self.request = dict(urllib.parse.parse_qsl(request.data.decode()))
        if self.error:
            raise self.error
        payload = base64.urlsafe_b64encode(json.dumps(self.claims).encode()).rstrip(b"=").decode()
        return json.dumps({"id_token": f"header.{payload}.signature"}).encode()


class Browser:
    """Keeps cookies between requests, as a person's browser does."""

    def __init__(self, app):
        self.app = app
        self.cookies = {}

    def send(self, method, path, origin=BASE):
        path, _, query = path.partition("?")
        event = {
            "rawPath": path,
            "queryStringParameters": dict(urllib.parse.parse_qsl(query)),
            "requestContext": {"domainName": HOST, "http": {"method": method}},
            "headers": {"origin": origin},
            "cookies": [f"{name}={value}" for name, value in self.cookies.items()],
        }
        response = self.app.respond(web.read_request(event))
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

    def post(self, path):
        return self.send("POST", path)

    def sign_in(self):
        location = self.get("/login")["headers"]["location"]
        state = dict(urllib.parse.parse_qsl(location))["state"]
        return self.get(f"/callback?code=abc&state={state}")


@pytest.fixture
def table(monkeypatch):
    monkeypatch.setenv("AWS_DEFAULT_REGION", "us-east-1")
    with mock_aws():
        yield boto3.resource("dynamodb").create_table(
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


@pytest.fixture
def cognito():
    return Cognito()


@pytest.fixture
def app(table, cognito):
    sign_in = SignIn(SIGN_IN_URL, ISSUER, "client", cognito)
    return web.App(Store(table), sign_in, frozenset({"ana@example.com", "bob@example.com"}))


@pytest.fixture
def browser(app):
    return Browser(app)


@pytest.fixture
def ana(browser):
    assert browser.sign_in()["statusCode"] == 303
    return browser


class TestSigningIn:
    def test_a_visitor_is_asked_to_sign_in(self, browser):
        assert "Sign in with Google" in browser.get()["body"]

    def test_goes_to_google_and_comes_back_signed_in(self, browser, cognito):
        location = browser.get("/login")["headers"]["location"]
        sent = dict(urllib.parse.parse_qsl(urllib.parse.urlsplit(location).query))
        assert location.startswith(f"{SIGN_IN_URL}/oauth2/authorize?")
        assert sent["identity_provider"] == "Google"
        assert sent["redirect_uri"] == f"{BASE}/callback"

        browser.get(f"/callback?code=abc&state={sent['state']}")

        assert cognito.request["code"] == "abc"
        assert cognito.request["code_verifier"]
        assert "Ana@example.com" in browser.get()["body"]
        assert web.SIGN_IN_COOKIE not in browser.cookies

    def test_cookies_are_kept_from_scripts_and_other_sites(self, browser):
        for cookie in browser.sign_in()["cookies"]:
            assert cookie.startswith("__Host-")
            assert cookie.endswith("Path=/; Secure; HttpOnly; SameSite=Lax")

    @pytest.mark.parametrize("query", ["", "?code=abc", "?code=abc&state=other"])
    def test_a_sign_in_this_browser_did_not_start_is_refused(self, browser, query):
        assert browser.get(f"/callback{query}")["statusCode"] == 400
        browser.get("/login")
        assert browser.get(f"/callback{query}")["statusCode"] == 400
        assert web.SESSION_COOKIE not in browser.cookies

    @pytest.mark.parametrize(
        "claims",
        [{"iss": "https://other"}, {"aud": "other"}, {"token_use": "access"}, {"exp": 1}],
    )
    def test_a_token_meant_for_something_else_is_refused(self, browser, cognito, claims):
        cognito.claims |= claims

        assert browser.sign_in()["statusCode"] == 400
        assert web.SESSION_COOKIE not in browser.cookies

    def test_a_refusal_from_cognito_is_reported(self, browser, cognito):
        cognito.error = urllib.error.URLError("refused")

        assert "try again" in browser.sign_in()["body"]

    @pytest.mark.parametrize("answer", [b"{}", b"not json", b'{"id_token": "nonsense"}'])
    def test_an_answer_without_a_token_is_refused(self, answer):
        sign_in = SignIn(SIGN_IN_URL, ISSUER, "client", lambda _: answer)

        with pytest.raises(SignInError):
            sign_in.finish("abc", Attempt("state", "verifier"), f"{BASE}/callback")

    @pytest.mark.parametrize(
        ("email", "verified", "status"),
        [
            ("Ana@example.com", "true", 303),
            ("Ana@example.com", "false", 403),
            ("eve@example.com", "true", 403),
        ],
    )
    def test_only_verified_invited_accounts_get_in(self, browser, cognito, email, verified, status):
        cognito.claims |= {"email": email, "email_verified": verified}

        assert browser.sign_in()["statusCode"] == status

    def test_taking_someone_off_the_invite_list_ends_their_access(self, ana, app):
        ana.app = web.App(app.store, app.sign_in, frozenset({"bob@example.com"}))

        assert "Sign in with Google" in ana.get()["body"]

    def test_a_new_email_address_on_the_same_google_account_is_followed(self, ana, cognito):
        cognito.claims["email"] = "bob@example.com"
        ana.sign_in()

        assert "bob@example.com" in ana.get()["body"]

    def test_an_email_address_is_shown_as_text(self, browser, app, cognito):
        cognito.claims["email"] = "<b>@example.com"
        browser.app = web.App(app.store, app.sign_in, frozenset({"<b>@example.com"}))
        browser.sign_in()

        assert "&lt;b&gt;@example.com" in browser.get()["body"]

    def test_signing_out_twice_is_harmless(self, ana):
        ana.post("/logout")

        assert ana.post("/logout")["statusCode"] == 303

    def test_signing_out_ends_the_session(self, ana):
        cookies = dict(ana.cookies)
        location = ana.post("/logout")["headers"]["location"]
        assert location.startswith(f"{SIGN_IN_URL}/logout?")

        ana.cookies = cookies  # someone who copied the cookie gets nothing from it
        assert "Sign in with Google" in ana.get()["body"]

    def test_a_session_expires(self, ana, monkeypatch):
        later = time.time() + store.SESSION_SECONDS + 1
        monkeypatch.setattr(store.time, "time", lambda: later)

        assert "Sign in with Google" in ana.get()["body"]


class TestRequests:
    @pytest.mark.parametrize("origin", ["https://evil.example", "null", ""])
    def test_forms_from_other_sites_are_refused(self, ana, origin):
        assert ana.send("POST", "/logout", origin=origin)["statusCode"] == 403
        assert "Ana@example.com" in ana.get()["body"]

    def test_a_session_without_an_account_is_signed_out(self, browser, app):
        browser.cookies[web.SESSION_COOKIE] = app.store.start_session("gone")

        assert "Sign in with Google" in browser.get()["body"]

    def test_unknown_addresses(self, ana):
        assert ana.get("/nope")["statusCode"] == 404
        assert ana.post("/nope")["statusCode"] == 404

    def test_a_request_with_nothing_optional(self):
        event = {
            "rawPath": "/",
            "requestContext": {"domainName": HOST, "http": {"method": "GET"}},
        }

        assert web.read_request(event) == web.Request("GET", "/", BASE)


def test_lambda_connects_the_app_from_its_settings(table, monkeypatch):
    settings = {
        "TABLE": table.name,
        "SIGN_IN_URL": SIGN_IN_URL,
        "ISSUER": ISSUER,
        "CLIENT_ID": "client",
        "INVITED_EMAILS": '["Ana@example.com", "bob@example.com"]',
    }
    for name, value in settings.items():
        monkeypatch.setenv(name, value)
    handler.connect.cache_clear()
    event = {"rawPath": "/", "requestContext": {"domainName": HOST, "http": {"method": "GET"}}}

    assert handler.handle(event, None)["statusCode"] == 200
    app = handler.connect()
    assert app.sign_in.client_id == "client"
    assert app.invited == {"ana@example.com", "bob@example.com"}
    handler.connect.cache_clear()


def test_fetch_reads_the_answer():
    class Answer(http.server.BaseHTTPRequestHandler):
        def do_GET(self):
            self.send_response(200)
            self.end_headers()
            self.wfile.write(b"hello")

        def log_message(self, format, *args):  # noqa: A002
            """Keep the test output clean."""

    with http.server.HTTPServer(("127.0.0.1", 0), Answer) as server:
        threading.Thread(target=server.handle_request, daemon=True).start()
        request = urllib.request.Request(f"http://127.0.0.1:{server.server_port}/")
        assert fetch(request) == b"hello"
