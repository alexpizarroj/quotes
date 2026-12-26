"""The app's web pages. Everything that came from a person goes through `escape` on its way out."""

from html import escape
from pathlib import Path

STYLE = (Path(__file__).parent / "style.css").read_text()


def security_headers(sign_in_url: str) -> dict[str, str]:
    return {
        # Signing out sends a form that ends up at Cognito, which is why form-action names it.
        "content-security-policy": (
            "default-src 'none'; style-src 'unsafe-inline'; base-uri 'none'; "
            f"frame-ancestors 'none'; form-action 'self' {sign_in_url}"
        ),
        "referrer-policy": "same-origin",
        "x-content-type-options": "nosniff",
    }


def _page(title: str, body: str) -> str:
    return (
        '<!doctype html><html lang="en"><meta charset="utf-8">'
        '<meta name="viewport" content="width=device-width, initial-scale=1">'
        f"<title>{escape(title)}</title><style>{STYLE}</style><main>{body}</main></html>"
    )


def welcome() -> str:
    return _page(
        "Quotes",
        "<h1>Quotes</h1><p>Keep the quotes you love, and see one each day.</p>"
        '<a class="button" href="/login">Sign in with Google</a>',
    )


def home(email: str) -> str:
    return _page(
        "Quotes",
        f"<h1>Quotes</h1><p>You are signed in as {escape(email)}.</p>"
        '<form method="post" action="/logout"><button>Sign out</button></form>',
    )


def not_invited(email: str) -> str:
    # Signing out first makes Cognito forget this account, so that another one can be chosen.
    return _page(
        "Not open yet",
        f"<h1>Not open yet</h1><p>Quotes isn't open to {escape(email)} yet.</p>"
        '<form method="post" action="/logout"><button>Use another account</button></form>',
    )


def sign_in_failed() -> str:
    return _page(
        "Sign-in didn't finish",
        "<h1>Sign-in didn't finish</h1><p>Something went wrong, or it was canceled.</p>"
        '<a class="button" href="/login">Try again</a>',
    )


def message(title: str, text: str) -> str:
    return _page(
        title,
        f"<h1>{escape(title)}</h1><p>{escape(text)}</p>"
        '<a class="button" href="/">Back to Quotes</a>',
    )
