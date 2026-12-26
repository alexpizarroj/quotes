"""The app's web pages. Everything a person typed goes through `escape` on its way out."""

import hashlib
import zoneinfo
from base64 import b64encode
from html import escape
from pathlib import Path

import pick
from quotes_app.entry import MAX_FIELD, MAX_TEXT, Problem
from quotes_app.store import Profile

STYLE = (Path(__file__).parent / "style.css").read_text()

# Tells the app the visitor's time zone when they first sign in. Without it they start on UTC.
SIGN_IN_SCRIPT = """
const link = document.getElementById("sign-in");
link.href += "?tz=" + encodeURIComponent(Intl.DateTimeFormat().resolvedOptions().timeZone);
"""


def security_headers(sign_in_url: str) -> dict[str, str]:
    script = b64encode(hashlib.sha256(SIGN_IN_SCRIPT.encode()).digest()).decode()
    return {
        # Signing out sends a form to Cognito, which is why form-action names it.
        "content-security-policy": (
            "default-src 'none'; style-src 'unsafe-inline'; base-uri 'none'; "
            f"frame-ancestors 'none'; script-src 'sha256-{script}'; "
            f"form-action 'self' {sign_in_url}"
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
        "<header><h1>Quotes</h1></header>"
        '<div class="today"><p class="quote">Keep the quotes you love, and see one each day.</p>'
        '<a class="button" id="sign-in" href="/login">Sign in with Google</a></div>'
        f"<script>{SIGN_IN_SCRIPT}</script>",
    )


def message(title: str, text: str) -> str:
    return _page(
        title,
        f"<h1>{escape(title)}</h1><p>{escape(text)}</p>"
        '<a class="button" href="/">Back to Quotes</a>',
    )


def _byline(quote: pick.Quote) -> str:
    return escape(", ".join(part for part in (quote["author"], quote["source"]) if part))


def _listed(quote: pick.Quote) -> str:
    tags = " ".join(f"#{tag}" for tag in quote["tags"])
    return (
        f'<li><div><p class="quote">{escape(quote["text"])}</p>'
        f'<div class="muted">{_byline(quote)} {escape(tags)}</div></div>'
        '<div class="actions">'
        f'<a class="button quiet" href="/edit?id={escape(quote["id"])}"'
        f' aria-label="Edit: {escape(quote["short"])}">Edit</a>'
        '<form method="post" action="/quotes/delete">'
        f'<input type="hidden" name="id" value="{escape(quote["id"])}">'
        f'<button class="quiet" aria-label="Delete: {escape(quote["short"])}">Delete</button>'
        "</form></div></li>"
    )


def _quote_form(action: str, button: str, quote: pick.Quote | None = None) -> str:
    fields = {"text": "", "author": "", "source": "", "tags": ""}
    if quote:
        fields = {**quote, "tags": " ".join(quote["tags"])}
    text, author, source, tags = (
        escape(fields[name]) for name in ("text", "author", "source", "tags")
    )
    hidden = f'<input type="hidden" name="id" value="{escape(quote["id"])}">' if quote else ""
    # A line break right after <textarea> is dropped by browsers, so one is added for them to drop.
    return (
        f'<form method="post" action="{action}">{hidden}'
        f'<label>Quote<textarea name="text" rows="4" maxlength="{MAX_TEXT}" required>'
        f"\n{text}</textarea></label><label>Author"
        f'<input name="author" maxlength="{MAX_FIELD}" value="{author}" required>'
        "</label><label>Source (optional)"
        f'<input name="source" maxlength="{MAX_FIELD}" value="{source}"></label>'
        "<label>Tags (optional, separated by spaces)"
        f'<input name="tags" maxlength="{MAX_FIELD}" value="{tags}"></label>'
        f"<button>{button}</button></form>"
    )


def edit(quote: pick.Quote) -> str:
    return _page(
        "Edit quote",
        f'<header><h1>Edit quote</h1><a class="button quiet" href="/">Cancel</a></header>'
        f"{_quote_form('/quotes/edit', 'Save changes', quote)}",
    )


def imported(added: int, repeated: int, problems: list[Problem]) -> str:
    rows = "".join(f"<li>Row {row}: {escape(reason)}</li>" for row, reason in problems)
    skipped = f"<p>{repeated} you already had, so they were skipped.</p>" if repeated else ""
    unread = (
        f"<h2>Rows that weren't added ({len(problems)})</h2>"
        "<p>Fix them in your spreadsheet and import the same file again. "
        f"Quotes you already have won't be added twice.</p><ul>{rows}</ul>"
        if problems
        else ""
    )
    return _page(
        "Import finished",
        f"<h1>Import finished</h1><p>Quotes added: {added}.</p>{skipped}{unread}"
        '<p><a class="button" href="/">Back to Quotes</a></p>',
    )


def home(
    profile: Profile,
    quotes: list[pick.Quote],
    today: pick.Quote | None,
    widget_url: str,
) -> str:
    if today:
        reroll = (
            '<form method="post" action="/reroll">'
            '<button class="quiet">Show another</button></form>'
            if len(quotes) > 1
            else ""
        )
        card = (
            f'<p class="quote">{escape(today["text"])}</p>'
            f'<p class="muted">{_byline(today)}</p>{reroll}'
        )
    else:
        card = '<p class="quote">Add your first quote and it will show up here.</p>'
    zones = "".join(
        f"<option{' selected' if zone == profile['timezone'] else ''}>{escape(zone)}</option>"
        for zone in sorted(zoneinfo.available_timezones())
    )
    return _page(
        "Quotes",
        f'<header><h1>Quotes</h1><form method="post" action="/logout"><span class="muted">'
        f'{escape(profile["email"])}</span> <button class="quiet">Sign out</button></form></header>'
        f'<section class="today" aria-label="Quote of the day">{card}</section>'
        f"<h2>Add a quote</h2>{_quote_form('/quotes', 'Save quote')}"
        "<h2>Import quotes</h2><p>In Google Sheets or Excel, make a sheet with the columns text, "
        "author, source and tags, and save it as CSV. "
        '<a href="/template.csv" download>Download a template</a>.</p>'
        '<form method="post" action="/import" enctype="multipart/form-data">'
        '<label>CSV file<input type="file" name="file" accept=".csv,text/csv" required></label>'
        '<button class="quiet">Import</button></form>'
        f"<h2>Your quotes ({len(quotes)})</h2><ul>{''.join(map(_listed, reversed(quotes)))}</ul>"
        "<h2>Widget link</h2><p>Your widgets read today's quote from this link. "
        "Anyone who has it can see your quote of the day, so keep it to yourself.</p>"
        f'<label>Private link<input readonly value="{escape(widget_url)}"></label>'
        '<form method="post" action="/widget-link">'
        '<button class="quiet">Replace this link</button></form>'
        '<h2>Time zone</h2><form method="post" action="/timezone">'
        f'<label>Your quote changes at 3 pm in<select name="timezone">{zones}</select></label>'
        '<button class="quiet">Save time zone</button></form>',
    )
