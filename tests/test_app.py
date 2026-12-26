"""The app with accounts, driven by the events Lambda sends, on an in-memory DynamoDB."""

import base64
import datetime
import http.server
import json
import re
import threading
import time
import urllib.error
import urllib.parse
import urllib.request

import boto3
import pytest
from botocore.exceptions import ClientError
from moto import mock_aws

from quotes_app import handler, store, web
from quotes_app.signin import Attempt, SignIn, SignInError, fetch
from quotes_app.store import Store

HOST = "example.lambda-url.us-east-1.on.aws"
BASE = f"https://{HOST}"
SIGN_IN_URL = "https://quotes.auth.us-east-1.amazoncognito.com"
ISSUER = "https://cognito-idp.us-east-1.amazonaws.com/pool"
NOON = datetime.datetime(2030, 1, 1, 12, tzinfo=datetime.UTC)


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
        self.now = NOON

    def send(self, method, path, form=None, origin=BASE):
        path, _, query = path.partition("?")
        event = {
            "rawPath": path,
            "queryStringParameters": dict(urllib.parse.parse_qsl(query)),
            "requestContext": {"domainName": HOST, "http": {"method": method}},
            "headers": {"origin": origin},
            "cookies": [f"{name}={value}" for name, value in self.cookies.items()],
            "body": base64.b64encode(urllib.parse.urlencode(form or {}).encode()).decode(),
            "isBase64Encoded": True,
        }
        response = self.app.respond(web.read_request(event), self.now)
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

    def post(self, path, **form):
        return self.send("POST", path, form)

    def sign_in(self, zone="America/La_Paz"):
        location = self.get(f"/login?tz={zone}")["headers"]["location"]
        state = dict(urllib.parse.parse_qsl(location))["state"]
        return self.get(f"/callback?code=abc&state={state}")

    def add(self, text, **form):
        return self.post("/quotes", **{"text": text, "author": "Someone", **form})

    def widget_path(self):
        link = re.search(rf'value="{BASE}(/w/[^"]+)"', self.get()["body"])
        assert link
        return link[1]

    def today(self):
        return json.loads(self.get(self.widget_path())["body"])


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
    return web.App(Store(table), sign_in, frozenset())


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
        location = browser.get("/login?tz=UTC")["headers"]["location"]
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
    def test_can_be_limited_to_some_accounts(self, app, cognito, email, verified, status):
        limited = web.App(app.store, app.sign_in, frozenset({"ana@example.com"}))
        cognito.claims |= {"email": email, "email_verified": verified}

        assert Browser(limited).sign_in()["statusCode"] == status

    def test_signing_in_again_keeps_the_account(self, ana, app):
        ana.add("Still here")
        path = ana.widget_path()

        again = Browser(app)
        again.sign_in("Asia/Tokyo")

        assert again.widget_path() == path
        assert "Still here" in again.get()["body"]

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


class TestQuotes:
    def test_saves_a_quote(self, ana):
        ana.add("One\r\nTwo", author=" Ana  B ", source="A book", tags="#focus, work #")

        quote = ana.today()
        assert quote["text"] == "One\nTwo"
        assert quote["paragraphs"] == ["One", "Two"]
        assert quote["author"] == "Ana B"
        assert quote["source"] == "A book"
        assert quote["tags"] == ["focus", "work"]

    def test_typed_html_is_shown_as_text(self, ana):
        ana.add("<script>alert(1)</script>", author='"><b>')

        body = ana.get()["body"]
        assert "<script>alert" not in body
        assert "<b>" not in body

    @pytest.mark.parametrize(
        "form",
        [
            {"text": " "},
            {"text": "x", "author": ""},
            {"text": "x" * 2001},
            {"text": "x", "tags": "x" * 201},
        ],
    )
    def test_refuses_a_quote_it_cannot_keep(self, ana, form):
        assert ana.add(**form)["statusCode"] == 400
        assert "Your quotes (0)" in ana.get()["body"]

    def test_deletes_a_quote_once(self, ana, app):
        ana.add("Going")
        quote_id = ana.today()["id"]

        ana.post("/quotes/delete", id=quote_id)
        ana.post("/quotes/delete", id=quote_id)

        assert app.store.quotes("ana") == []
        assert app.store.profile("ana")["quote_count"] == 0

    def test_an_account_can_only_hold_so_many(self, ana, monkeypatch):
        monkeypatch.setattr(store, "MAX_QUOTES", 1)

        assert ana.add("First")["statusCode"] == 303
        assert ana.add("Second")["statusCode"] == 400

    def test_people_never_see_or_touch_each_others_quotes(self, ana, app, cognito):
        ana.add("Private to Ana")
        quote_id = ana.today()["id"]
        cognito.claims["sub"] = "bob"
        bob = Browser(app)
        bob.sign_in()

        bob.post("/quotes/delete", id=quote_id)

        assert "Private to Ana" not in bob.get()["body"]
        assert "Private to Ana" in ana.get()["body"]

    def test_reads_a_collection_longer_than_one_page(self, app):
        # DynamoDB returns at most 1 MB at a time.
        app.store.create_account("ana", "ana@example.com", "UTC")
        for _ in range(3):
            app.store.add_quote("ana", "x" * 380_000, "Someone", "", [])

        assert len(app.store.quotes("ana")) == 3

    def test_an_unexpected_database_error_is_not_hidden(self, app):
        with pytest.raises(ClientError):
            app.store.add_quote("ana", "x" * 500_000, "Someone", "", [])


class TestQuoteOfTheDay:
    def test_stays_the_same_all_day_and_never_repeats_early(self, ana):
        for number in range(4):
            ana.add(f"Quote {number}")
        shown = []
        for _ in range(4):
            shown.append(ana.today()["id"])
            assert ana.today()["id"] == shown[-1]
            ana.now += datetime.timedelta(days=1)

        assert len(set(shown)) == 4

    def test_the_day_changes_at_midnight_where_the_person_is(self, ana):
        ana.add("Hello")
        ana.now = datetime.datetime(2030, 1, 2, 3, 59, tzinfo=datetime.UTC)
        assert ana.today()["date"] == "2030-01-01"

        ana.post("/timezone", timezone="Asia/Tokyo")
        assert ana.today()["date"] == "2030-01-02"

    def test_deleting_todays_quote_picks_another(self, ana):
        ana.add("One")
        ana.add("Two")
        first = ana.today()["id"]

        ana.post("/quotes/delete", id=first)

        assert ana.today()["id"] != first

    def test_an_unknown_time_zone_is_refused(self, ana):
        assert ana.post("/timezone", timezone="Mars/Base")["statusCode"] == 400

    def test_an_unknown_time_zone_at_sign_in_becomes_utc(self, browser, app):
        browser.sign_in("Mars/Base")

        assert app.store.profile("ana")["timezone"] == "UTC"


class TestWidgetLink:
    def test_works_without_signing_in(self, ana, app):
        ana.add("On my desktop")

        response = Browser(app).get(ana.widget_path())

        assert response["statusCode"] == 200
        assert json.loads(response["body"])["text"] == "On my desktop"

    def test_says_so_when_there_are_no_quotes(self, ana):
        assert ana.get(ana.widget_path())["statusCode"] == 404

    def test_replacing_it_turns_the_old_one_off(self, ana):
        ana.add("Hello")
        old = ana.widget_path()

        ana.post("/widget-link")

        assert ana.widget_path() != old
        assert ana.get(old)["statusCode"] == 404
        assert ana.today()["text"] == "Hello"


class TestRequests:
    @pytest.mark.parametrize("origin", ["https://evil.example", "null", ""])
    def test_forms_from_other_sites_are_refused(self, ana, origin):
        response = ana.send("POST", "/quotes", {"text": "x", "author": "y"}, origin=origin)

        assert response["statusCode"] == 403
        assert "Your quotes (0)" in ana.get()["body"]

    def test_changes_need_a_session(self, browser):
        assert browser.add("x")["headers"]["location"] == "/"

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
    boto3.client("ssm").put_parameter(Name="/quotes/client-id", Value="client", Type="String")
    settings = {
        "TABLE": table.name,
        "SIGN_IN_URL": SIGN_IN_URL,
        "ISSUER": ISSUER,
        "CLIENT_ID_PARAMETER": "/quotes/client-id",
        "ALLOWED_EMAILS": "Ana@example.com, bob@example.com",
    }
    for name, value in settings.items():
        monkeypatch.setenv(name, value)
    handler.connect.cache_clear()
    event = {"rawPath": "/", "requestContext": {"domainName": HOST, "http": {"method": "GET"}}}

    assert handler.handle(event, None)["statusCode"] == 200
    app = handler.connect()
    assert app.sign_in.client_id == "client"
    assert app.allowed_emails == {"ana@example.com", "bob@example.com"}
    handler.connect.cache_clear()


def test_fetch_reads_the_answer():
    class Answer(http.server.BaseHTTPRequestHandler):
        def do_GET(self):
            self.send_response(200)
            self.end_headers()
            self.wfile.write(b"hello")

        def log_message(self, format, *args):  # noqa: A002, ARG002
            """Keep the test output clean."""

    with http.server.HTTPServer(("127.0.0.1", 0), Answer) as server:
        threading.Thread(target=server.handle_request, daemon=True).start()
        request = urllib.request.Request(f"http://127.0.0.1:{server.server_port}/")
        assert fetch(request) == b"hello"
