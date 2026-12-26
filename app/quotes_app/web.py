"""Turns a request into a response: which page, for whom, and what it changes."""

import base64
import datetime
import email.parser
import email.policy
import json
import urllib.parse
import zoneinfo
from dataclasses import dataclass, field
from typing import Any

from quotes_app import pages
from quotes_app.entry import TEMPLATE, Entry, InvalidEntryError, Problem, clean, read_csv
from quotes_app.signin import Attempt, SignIn, SignInError
from quotes_app.store import MAX_QUOTES, SESSION_SECONDS, Profile, Store, TooManyQuotesError

# Browsers only accept a "__Host-" cookie from this exact host, over HTTPS.
SESSION_COOKIE = "__Host-session"
SIGN_IN_COOKIE = "__Host-sign-in"
SIGN_IN_SECONDS = 600
# The quote of the day changes at this hour, in the account's time zone.
CHANGE_HOUR = datetime.timedelta(hours=15)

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
    """Read the event API Gateway sends."""
    http = event["requestContext"]["http"]
    headers = event.get("headers", {})
    body = (event.get("body") or "").encode()
    if event.get("isBase64Encoded"):
        body = base64.b64decode(body)
    pairs = (cookie.partition("=") for cookie in event.get("cookies", []))
    return Request(
        method=http["method"],
        path=event["rawPath"],
        base=f"https://{event['requestContext']['domainName']}",
        query=event.get("queryStringParameters") or {},
        form=_read_form(headers.get("content-type", ""), body),
        cookies={name.strip(): value for name, _, value in pairs},
        origin=headers.get("origin", ""),
    )


def _read_form(content_type: str, body: bytes) -> dict[str, str]:
    if not content_type.startswith("multipart/form-data"):
        return dict(urllib.parse.parse_qsl(body.decode(errors="replace")))
    # A form with a file is laid out like an email with attachments.
    parser = email.parser.BytesParser(policy=email.policy.HTTP)
    message = parser.parsebytes(f"Content-Type: {content_type}\r\n\r\n".encode() + body)
    return {
        str(part.get_param("name", header="content-disposition")): _decode(
            part.get_payload(decode=True) or b""  # ty: ignore[invalid-argument-type]
        )
        for part in message.iter_parts()
    }


def _decode(content: bytes) -> str:
    try:
        return content.decode("utf-8-sig")
    except UnicodeDecodeError:
        return content.decode("cp1252", errors="replace")  # What Excel on Windows saves by default.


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


def _template() -> Response:
    headers = {
        "content-type": "text/csv; charset=utf-8",
        "content-disposition": 'attachment; filename="quotes-template.csv"',
    }
    # Excel needs the mark at the start to read accents correctly.
    return {"statusCode": 200, "headers": headers, "body": "\ufeff" + TEMPLATE}


@dataclass(frozen=True)
class App:
    store: Store
    sign_in: SignIn
    invited: frozenset[str]  # The invite list, in lower case.

    def respond(  # noqa: PLR0911 - one for each address
        self, request: Request, now: datetime.datetime
    ) -> Response:
        if request.method == "POST":
            return self._submit(request, now)
        match request.path.split("/")[1:]:
            case [""]:
                return self._home(request, now)
            case ["w", token, "today.json"]:
                return self._widget(token, now)
            case ["edit"]:
                return self._edit_page(request)
            case ["template.csv"]:
                return _template()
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
        profile = self._invited_profile(user) if user else None
        return (user, profile) if user and profile else None

    def _invited_profile(self, user: str) -> Profile | None:
        """The person's profile, as long as they are still on the invite list."""
        profile = self.store.profile(user)
        return profile if profile and profile["email"].lower() in self.invited else None

    # Reading

    def _home(self, request: Request, now: datetime.datetime) -> Response:
        account = self._signed_in(request)
        if not account:
            return self._html(200, pages.welcome())
        user, profile = account
        today = self.store.quote_for(user, _quote_day(profile, now))
        widget_url = f"{request.base}/w/{profile['widget_token']}/today.json"
        return self._html(200, pages.home(profile, self.store.quotes(user), today, widget_url))

    def _widget(self, token: str, now: datetime.datetime) -> Response:
        """Today's quote, in the same format as the today.json on GitHub Pages."""
        user = self.store.widget_owner(token)
        profile = self._invited_profile(user) if user else None
        if not user or not profile:
            return _json(
                404, {"error": "This widget link does not work. It may have been replaced."}
            )
        date = _quote_day(profile, now)
        quote = self.store.quote_for(user, date)
        if not quote:
            return _json(404, {"error": "There are no quotes yet."})
        return _json(200, {"date": date, **quote, "paragraphs": quote["text"].split("\n")})

    def _edit_page(self, request: Request) -> Response:
        account = self._signed_in(request)
        quote = self.store.quote(account[0], request.query.get("id", "")) if account else None
        return self._html(200, pages.edit(quote)) if quote else _redirect("/")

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
        if not person.email_verified or person.email.lower() not in self.invited:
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

    def _submit(self, request: Request, now: datetime.datetime) -> Response:
        if request.origin != request.base:
            # Another site must not be able to submit a form as the person signed in here.
            return self._message(403, "Not allowed", "That form was sent from another site.")
        account = self._signed_in(request)
        if not account:
            return _redirect("/")
        user, profile = account
        try:
            page = self._change(request, user, profile, _quote_day(profile, now))
        except InvalidEntryError as error:
            return self._message(400, "Not saved", str(error))
        except TooManyQuotesError:
            full = f"An account can hold {MAX_QUOTES} quotes. Delete some first."
            return self._message(400, "Not saved", full)
        return page or _redirect("/")

    def _change(self, request: Request, user: str, profile: Profile, day: str) -> Response | None:
        """Make the change. Returns what to show, if that isn't simply the home page."""
        form = request.form
        match request.path:
            case "/quotes":
                self.store.add_quotes(user, [_entry(form)])
            case "/quotes/edit":
                self.store.edit_quote(user, form.get("id", ""), _entry(form))
            case "/quotes/delete":
                self.store.delete_quote(user, form.get("id", ""))
            case "/reroll":
                self.store.reroll(user, day)
            case "/import":
                return self._import(user, form.get("file", ""))
            case "/widget-link":
                self.store.replace_widget_link(user, profile["widget_token"])
            case "/timezone":
                return self._set_timezone(user, form.get("timezone", ""))
            case "/logout":
                return self._sign_out(request)
            case _:
                return self._message(404, "Not found", "There is nothing at this address.")
        return None

    def _import(self, user: str, content: str) -> Response:
        """Add the quotes in a CSV file that the person doesn't have yet."""
        rows, problems = read_csv(content)
        existing = self.store.quotes(user)
        known = {" ".join(quote["text"].split()) for quote in existing}
        new: list[Entry] = []
        repeated = 0
        for row, entry in rows:
            if entry.key in known:
                repeated += 1
            elif len(existing) + len(new) >= MAX_QUOTES:
                problems.append(Problem(row, f"An account can hold {MAX_QUOTES} quotes."))
            else:
                known.add(entry.key)
                new.append(entry)
        self.store.add_quotes(user, new)
        return self._html(200, pages.imported(len(new), repeated, sorted(problems)))

    def _set_timezone(self, user: str, name: str) -> Response | None:
        zone = _known_zone(name)
        if not zone:
            return self._message(400, "Unknown time zone", "Pick one from the list.")
        self.store.set_timezone(user, zone)
        return None

    def _sign_out(self, request: Request) -> Response:
        self.store.end_session(request.cookies[SESSION_COOKIE])
        # Cognito keeps its own session, so it has to sign the browser out as well.
        url = self.sign_in.sign_out_url(f"{request.base}/")
        return _redirect(url, _cookie(SESSION_COOKIE, "", 0))


def _entry(form: dict[str, str]) -> Entry:
    return clean(*(form.get(name, "") for name in ("text", "author", "source", "tags")))


def _known_zone(name: str) -> str | None:
    return name if name in zoneinfo.available_timezones() else None


def _quote_day(profile: Profile, now: datetime.datetime) -> str:
    """The date the current quote day started on, where the person is."""
    local = now.astimezone(zoneinfo.ZoneInfo(profile["timezone"]))
    return (local - CHANGE_HOUR).date().isoformat()
