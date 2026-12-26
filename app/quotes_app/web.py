"""Turns a request into a response: which page, for whom, and what it changes."""

import base64
import datetime
import json
import urllib.parse
import zoneinfo
from dataclasses import dataclass, field
from typing import Any

from quotes_app import pages
from quotes_app.signin import Attempt, SignIn, SignInError
from quotes_app.store import MAX_QUOTES, SESSION_SECONDS, Profile, Store, TooManyQuotesError

# Browsers only accept a "__Host-" cookie from this exact host, over HTTPS.
SESSION_COOKIE = "__Host-session"
SIGN_IN_COOKIE = "__Host-sign-in"
SIGN_IN_SECONDS = 600
MAX_TEXT = 2000
MAX_FIELD = 200

Response = dict[str, Any]


@dataclass(frozen=True)
class Request:
    method: str
    path: str
    base: str
    query: dict[str, str] = field(default_factory=dict)
    form: dict[str, str] = field(default_factory=dict)
    cookies: dict[str, str] = field(default_factory=dict)
    origin: str = ""


def read_request(event: dict[str, Any]) -> Request:
    """Read the event a Lambda function URL sends."""
    http = event["requestContext"]["http"]
    body = event.get("body") or ""
    if event.get("isBase64Encoded"):
        body = base64.b64decode(body).decode(errors="replace")
    pairs = (cookie.partition("=") for cookie in event.get("cookies", []))
    return Request(
        method=http["method"],
        path=event["rawPath"],
        base=f"https://{event['requestContext']['domainName']}",
        query=event.get("queryStringParameters") or {},
        form=dict(urllib.parse.parse_qsl(body)),
        cookies={name.strip(): value for name, _, value in pairs},
        origin=event.get("headers", {}).get("origin", ""),
    )


def _cookie(name: str, value: str, seconds: int) -> str:
    return f"{name}={value}; Max-Age={seconds}; Path=/; Secure; HttpOnly; SameSite=Lax"


def _redirect(url: str, *cookies: str) -> Response:
    headers = {"location": url, "cache-control": "no-store"}
    return {"statusCode": 303, "headers": headers, "cookies": list(cookies)}


def _json(status: int, data: object) -> Response:
    headers = {"content-type": "application/json; charset=utf-8", "cache-control": "no-store"}
    return {
        "statusCode": status,
        "headers": headers,
        "body": json.dumps(data, ensure_ascii=False),
    }


@dataclass(frozen=True)
class App:
    store: Store
    sign_in: SignIn
    allowed_emails: frozenset[str]  # Who may sign in. Empty means anyone with a Google account.

    def respond(self, request: Request, now: datetime.datetime) -> Response:
        if request.method == "POST":
            return self._submit(request)
        match request.path.split("/")[1:]:
            case [""]:
                return self._home(request, now)
            case ["w", token, "today.json"]:
                return self._widget(token, now)
            case ["login"]:
                return self._start_sign_in(request)
            case ["callback"]:
                return self._finish_sign_in(request)
        return self._message(404, "Not found", "There is nothing at this address.")

    def _html(self, status: int, html: str) -> Response:
        headers = {
            "content-type": "text/html; charset=utf-8",
            "cache-control": "no-store",
            **pages.security_headers(self.sign_in.url),
        }
        return {"statusCode": status, "headers": headers, "body": html}

    def _message(self, status: int, title: str, text: str) -> Response:
        return self._html(status, pages.message(title, text))

    def _signed_in(self, request: Request) -> tuple[str, Profile] | None:
        token = request.cookies.get(SESSION_COOKIE)
        user = self.store.session_user(token) if token else None
        profile = self.store.profile(user) if user else None
        return (user, profile) if user and profile else None

    # Reading

    def _home(self, request: Request, now: datetime.datetime) -> Response:
        account = self._signed_in(request)
        if not account:
            return self._html(200, pages.welcome())
        user, profile = account
        today = self.store.quote_for(user, _local_date(profile, now))
        widget_url = f"{request.base}/w/{profile['widget_token']}/today.json"
        return self._html(200, pages.home(profile, self.store.quotes(user), today, widget_url))

    def _widget(self, token: str, now: datetime.datetime) -> Response:
        """Today's quote, in the same format as the today.json on GitHub Pages."""
        user = self.store.widget_owner(token)
        profile = self.store.profile(user) if user else None
        if not user or not profile:
            return _json(
                404, {"error": "This widget link does not work. It may have been replaced."}
            )
        date = _local_date(profile, now)
        quote = self.store.quote_for(user, date)
        if not quote:
            return _json(404, {"error": "There are no quotes yet."})
        return _json(200, {"date": date, **quote, "paragraphs": quote["text"].split("\n")})

    # Signing in

    def _start_sign_in(self, request: Request) -> Response:
        url, attempt = self.sign_in.start(f"{request.base}/callback")
        zone = _known_zone(request.query.get("tz", "")) or "UTC"
        remembered = f"{attempt.state}.{attempt.verifier}.{urllib.parse.quote(zone, safe='')}"
        return _redirect(url, _cookie(SIGN_IN_COOKIE, remembered, SIGN_IN_SECONDS))

    def _finish_sign_in(self, request: Request) -> Response:
        failed = self._message(400, "Sign-in didn't finish", "Go back to Quotes and try again.")
        match request.cookies.get(SIGN_IN_COOKIE, "").split("."):
            case [state, verifier, zone] if state and state == request.query.get("state"):
                attempt = Attempt(state, verifier)
            case _:
                return failed
        try:
            person = self.sign_in.finish(
                request.query.get("code", ""), attempt, f"{request.base}/callback"
            )
        except SignInError as error:
            print(f"sign-in failed: {error}: {error.__cause__}")
            return failed
        if self.allowed_emails and not (
            person.email_verified and person.email.lower() in self.allowed_emails
        ):
            return self._message(
                403, "Not open yet", "Quotes isn't open to this Google account yet."
            )
        timezone = _known_zone(urllib.parse.unquote(zone)) or "UTC"
        self.store.create_account(person.user, person.email, timezone)
        return _redirect(
            "/",
            _cookie(SESSION_COOKIE, self.store.start_session(person.user), SESSION_SECONDS),
            _cookie(SIGN_IN_COOKIE, "", 0),
        )

    # Changing things

    def _submit(self, request: Request) -> Response:
        if request.origin != request.base:
            # Another site must not be able to submit a form as the person signed in here.
            return self._message(403, "Not allowed", "That form was sent from another site.")
        account = self._signed_in(request)
        return self._change(request, *account) if account else _redirect("/")

    def _change(self, request: Request, user: str, profile: Profile) -> Response:
        match request.path:
            case "/quotes":
                return self._add_quote(user, request.form)
            case "/quotes/delete":
                self.store.delete_quote(user, request.form.get("id", ""))
            case "/widget-link":
                self.store.replace_widget_link(user, profile["widget_token"])
            case "/timezone":
                return self._set_timezone(user, request.form.get("timezone", ""))
            case "/logout":
                return self._sign_out(request)
            case _:
                return self._message(404, "Not found", "There is nothing at this address.")
        return _redirect("/")

    def _set_timezone(self, user: str, name: str) -> Response:
        zone = _known_zone(name)
        if not zone:
            return self._message(400, "Unknown time zone", "Pick one from the list.")
        self.store.set_timezone(user, zone)
        return _redirect("/")

    def _sign_out(self, request: Request) -> Response:
        self.store.end_session(request.cookies[SESSION_COOKIE])
        # Cognito keeps its own session, so it has to sign the browser out as well.
        url = self.sign_in.sign_out_url(f"{request.base}/")
        return _redirect(url, _cookie(SESSION_COOKIE, "", 0))

    def _add_quote(self, user: str, form: dict[str, str]) -> Response:
        # Browsers send line breaks as "\r\n".
        text = form.get("text", "").replace("\r\n", "\n").strip()
        author, source, tags = (
            " ".join(form.get(name, "").split()) for name in ("author", "source", "tags")
        )
        if not text or not author:
            return self._message(400, "Quote not saved", "A quote needs its text and an author.")
        if len(text) > MAX_TEXT or max(len(author), len(source), len(tags)) > MAX_FIELD:
            return self._message(400, "Quote not saved", "Part of it is too long.")
        names = [tag.strip("#") for tag in tags.replace(",", " ").split()]
        try:
            self.store.add_quote(user, text, author, source, [name for name in names if name])
        except TooManyQuotesError:
            return self._message(
                400,
                "Quote not saved",
                f"An account can hold {MAX_QUOTES} quotes. Delete one first.",
            )
        return _redirect("/")


def _known_zone(name: str) -> str | None:
    return name if name in zoneinfo.available_timezones() else None


def _local_date(profile: Profile, now: datetime.datetime) -> str:
    return now.astimezone(zoneinfo.ZoneInfo(profile["timezone"])).date().isoformat()
