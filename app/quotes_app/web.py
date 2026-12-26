"""Turns a request into a response: which page, for whom, and what it changes."""

from dataclasses import dataclass, field
from typing import Any

from quotes_app import pages
from quotes_app.signin import Attempt, SignIn, SignInError
from quotes_app.store import SESSION_SECONDS, Store

# Browsers only accept a "__Host-" cookie from this exact host, over HTTPS.
SESSION_COOKIE = "__Host-session"
SIGN_IN_COOKIE = "__Host-sign-in"
SIGN_IN_SECONDS = 600

Response = dict[str, Any]


@dataclass(frozen=True)
class Request:
    method: str
    path: str
    base: str
    query: dict[str, str] = field(default_factory=dict)
    cookies: dict[str, str] = field(default_factory=dict)
    origin: str = ""

    @property
    def callback(self) -> str:
        """Where Cognito sends the browser back to. Both steps of a sign-in must name the same."""
        return f"{self.base}/callback"


def read_request(event: dict[str, Any]) -> Request:
    """Read the event API Gateway sends."""
    http = event["requestContext"]["http"]
    pairs = (cookie.partition("=") for cookie in event.get("cookies", []))
    return Request(
        method=http["method"],
        path=event["rawPath"],
        base=f"https://{event['requestContext']['domainName']}",
        query=event.get("queryStringParameters") or {},
        cookies={name.strip(): value for name, _, value in pairs},
        origin=event.get("headers", {}).get("origin", ""),
    )


def _cookie(name: str, value: str, seconds: int) -> str:
    return f"{name}={value}; Max-Age={seconds}; Path=/; Secure; HttpOnly; SameSite=Lax"


def _redirect(url: str, *cookies: str) -> Response:
    headers = {"location": url, "cache-control": "no-store"}
    return {"statusCode": 303, "headers": headers, "cookies": list(cookies)}


@dataclass(frozen=True)
class App:
    store: Store
    sign_in: SignIn
    invited: frozenset[str]  # The invite list, in lower case.

    def respond(self, request: Request) -> Response:
        match request.method, request.path:
            case "GET", "/":
                return self._home(request)
            case "GET", "/login":
                return self._start_sign_in(request)
            case "GET", "/callback":
                return self._finish_sign_in(request)
            case "POST", "/logout":
                return self._sign_out(request)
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

    def _home(self, request: Request) -> Response:
        email = self._signed_in(request)
        return self._html(200, pages.home(email) if email else pages.welcome())

    def _signed_in(self, request: Request) -> str | None:
        """The email address of who is signed in, as long as they are still on the invite list."""
        token = request.cookies.get(SESSION_COOKIE)
        account_id = self.store.session_account(token) if token else None
        email = self.store.email(account_id) if account_id else None
        return email if email and self._is_invited(email) else None

    def _is_invited(self, email: str) -> bool:
        return email.lower() in self.invited

    def _start_sign_in(self, request: Request) -> Response:
        url, attempt = self.sign_in.start(request.callback)
        return _redirect(url, _cookie(SIGN_IN_COOKIE, ".".join(attempt), SIGN_IN_SECONDS))

    def _finish_sign_in(self, request: Request) -> Response:
        failed = self._html(400, pages.sign_in_failed())
        state, _, verifier = request.cookies.get(SIGN_IN_COOKIE, "").partition(".")
        if not state or state != request.query.get("state"):
            return failed
        code = request.query.get("code")
        if not code:
            print(f"sign-in failed: {request.query!r}")
            return failed
        try:
            person = self.sign_in.finish(
                code,
                Attempt(state, verifier),
                request.callback,
            )
        except SignInError as error:
            print(f"sign-in failed: {error}: {error.__cause__}")
            return failed
        if not person.email_verified or not self._is_invited(person.email):
            return self._html(403, pages.not_invited(person.email))
        self.store.save_account(person.account_id, person.email)
        return _redirect(
            "/",
            _cookie(SESSION_COOKIE, self.store.start_session(person.account_id), SESSION_SECONDS),
            _cookie(SIGN_IN_COOKIE, "", 0),
        )

    def _sign_out(self, request: Request) -> Response:
        if request.origin != request.base:
            # Another site must not be able to submit a form as the person signed in here.
            return self._message(403, "Not allowed", "That form was sent from another site.")
        token = request.cookies.get(SESSION_COOKIE)
        if token:
            self.store.end_session(token)
        # Cognito keeps its own session, so it has to sign the browser out as well.
        url = self.sign_in.sign_out_url(f"{request.base}/")
        return _redirect(url, _cookie(SESSION_COOKIE, "", 0))
