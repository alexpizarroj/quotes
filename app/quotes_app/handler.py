"""Where Lambda starts: connects the app to AWS and answers one request."""

import datetime
import functools
import os
from typing import Any

import boto3

from quotes_app.signin import SignIn
from quotes_app.store import Store
from quotes_app.web import App, Response, read_request


@functools.cache  # Lambda reuses a running copy for later requests, so this happens once per copy.
def connect() -> App:
    # The client id can't be an environment variable: Cognito needs the function's address before
    # it can create the client, so the function has to exist first.
    parameter = boto3.client("ssm").get_parameter(Name=os.environ["CLIENT_ID_PARAMETER"])
    emails = os.environ["ALLOWED_EMAILS"].lower().replace(",", " ").split()
    return App(
        store=Store(boto3.resource("dynamodb").Table(os.environ["TABLE"])),
        sign_in=SignIn(
            url=os.environ["SIGN_IN_URL"],
            issuer=os.environ["ISSUER"],
            client_id=parameter["Parameter"]["Value"],
        ),
        allowed_emails=frozenset(emails),
    )


def handle(event: dict[str, Any], _context: object) -> Response:
    return connect().respond(read_request(event), datetime.datetime.now(datetime.UTC))
