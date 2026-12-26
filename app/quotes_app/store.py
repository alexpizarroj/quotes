"""Everything the app keeps in DynamoDB.

One table holds every kind of item. PK groups what is read together and SK tells items apart:

    PK               SK           What it is
    USER#<user>      PROFILE      time zone, widget token and number of quotes
    USER#<user>      QUOTE#<id>   one quote; ids sort by when the quote was added
    USER#<user>      DAY#<date>   the quote picked for that date
    WIDGET#<token>   WIDGET       whose quotes a widget link shows
    SESSION#<hash>   SESSION      a signed-in browser; DynamoDB removes it once `expires` passes
"""

import hashlib
import secrets
import time
from typing import Any, TypedDict

from boto3.dynamodb.conditions import Key
from botocore.exceptions import ClientError

import pick

MAX_QUOTES = 500
SESSION_SECONDS = 30 * 24 * 60 * 60


class Profile(TypedDict):
    email: str
    timezone: str
    widget_token: str
    quote_count: int


class TooManyQuotesError(Exception):
    """The person already has as many quotes as an account may hold."""


def _user(user: str) -> str:
    return f"USER#{user}"


def _session_key(token: str) -> dict[str, str]:
    # Only a hash is stored, so reading the table is not enough to sign in as someone.
    return {"PK": f"SESSION#{hashlib.sha256(token.encode()).hexdigest()}", "SK": "SESSION"}


def _widget_key(token: str) -> dict[str, str]:
    return {"PK": f"WIDGET#{token}", "SK": "WIDGET"}


class Store:
    def __init__(self, table: Any) -> None:  # noqa: ANN401 - boto3 builds its classes at runtime
        self.table = table

    # Accounts

    def create_account(self, user: str, email: str, timezone: str) -> None:
        """Set up a person's profile and widget link, unless they already have them."""
        token = secrets.token_urlsafe(24)
        profile = {
            "PK": _user(user),
            "SK": "PROFILE",
            "email": email,
            "timezone": timezone,
            "widget_token": token,
            "quote_count": 0,
        }
        self._write_together(
            {"Put": {"Item": profile, "ConditionExpression": "attribute_not_exists(PK)"}},
            {"Put": {"Item": {**_widget_key(token), "user": user}}},
        )

    def profile(self, user: str) -> Profile | None:
        item = self._get({"PK": _user(user), "SK": "PROFILE"})
        if item is None:
            return None
        return {
            "email": item["email"],
            "timezone": item["timezone"],
            "widget_token": item["widget_token"],
            "quote_count": int(item["quote_count"]),
        }

    def set_timezone(self, user: str, timezone: str) -> None:
        self.table.update_item(
            Key={"PK": _user(user), "SK": "PROFILE"},
            UpdateExpression="SET #timezone = :timezone",
            ConditionExpression="attribute_exists(PK)",
            ExpressionAttributeNames={"#timezone": "timezone"},
            ExpressionAttributeValues={":timezone": timezone},
        )

    # Widget links

    def widget_owner(self, token: str) -> str | None:
        item = self._get(_widget_key(token))
        return item["user"] if item else None

    def replace_widget_link(self, user: str, old: str) -> None:
        """Give the person a new widget link. The old one stops working at once."""
        new = secrets.token_urlsafe(24)
        self._write_together(
            {
                "Update": {
                    "Key": {"PK": _user(user), "SK": "PROFILE"},
                    "UpdateExpression": "SET widget_token = :new",
                    "ConditionExpression": "widget_token = :old",
                    "ExpressionAttributeValues": {":new": new, ":old": old},
                }
            },
            {"Delete": {"Key": _widget_key(old)}},
            {"Put": {"Item": {**_widget_key(new), "user": user}}},
        )

    # Sessions

    def start_session(self, user: str) -> str:
        token = secrets.token_urlsafe(32)
        expires = int(time.time()) + SESSION_SECONDS
        self.table.put_item(Item={**_session_key(token), "user": user, "expires": expires})
        return token

    def session_user(self, token: str) -> str | None:
        item = self._get(_session_key(token))
        # DynamoDB can take days to remove an expired item, so the time is checked here too.
        if item is None or item["expires"] < time.time():
            return None
        return item["user"]

    def end_session(self, token: str) -> None:
        self.table.delete_item(Key=_session_key(token))

    # Quotes

    def add_quote(self, user: str, text: str, author: str, source: str, tags: list[str]) -> None:
        item = {
            "PK": _user(user),
            "SK": f"QUOTE#{time.time_ns():020d}-{secrets.token_hex(3)}",
            "text": text,
            "author": author,
            "source": source,
            "tags": tags,
        }
        added = self._write_together(
            {
                "Update": {
                    "Key": {"PK": _user(user), "SK": "PROFILE"},
                    "UpdateExpression": "ADD quote_count :one",
                    "ConditionExpression": "quote_count < :most",
                    "ExpressionAttributeValues": {":one": 1, ":most": MAX_QUOTES},
                }
            },
            {"Put": {"Item": item}},
        )
        if not added:
            raise TooManyQuotesError

    def delete_quote(self, user: str, quote_id: str) -> None:
        self._write_together(
            {
                "Delete": {
                    "Key": {"PK": _user(user), "SK": f"QUOTE#{quote_id}"},
                    "ConditionExpression": "attribute_exists(PK)",
                }
            },
            {
                "Update": {
                    "Key": {"PK": _user(user), "SK": "PROFILE"},
                    "UpdateExpression": "ADD quote_count :less",
                    "ExpressionAttributeValues": {":less": -1},
                }
            },
        )

    def quotes(self, user: str) -> list[pick.Quote]:
        """Every quote the person has, oldest first."""
        return [_quote(item) for item in self._items(user, "QUOTE#")]

    # The quote of the day

    def quote_for(self, user: str, date: str) -> pick.Quote | None:
        """The person's quote for a date, picked the first time anything asks for it."""
        day = self._get({"PK": _user(user), "SK": f"DAY#{date}"})
        if day:
            item = self._get({"PK": _user(user), "SK": f"QUOTE#{day['quote']}"})
            if item:
                return _quote(item)
        quotes = self.quotes(user)
        if not quotes:
            return None
        history: list[pick.HistoryEntry] = [
            {
                "date": item["SK"].removeprefix("DAY#"),
                "id": item["quote"],
                "author": "",
                "short": "",
            }
            for item in self._items(user, "DAY#")
        ]
        # The pick depends only on the date, the quotes and the history, so two devices asking at
        # the same moment choose the same quote and either write can win.
        quote, _ = pick.pick(quotes, history, date)
        self.table.put_item(
            Item={"PK": _user(user), "SK": f"DAY#{date}", "quote": quote["id"]},
        )
        return quote

    # DynamoDB

    def _get(self, key: dict[str, str]) -> dict[str, Any] | None:
        # A consistent read, so a page loaded right after a change always shows it.
        return self.table.get_item(Key=key, ConsistentRead=True).get("Item")

    def _items(self, user: str, prefix: str) -> list[dict[str, Any]]:
        query = {
            "KeyConditionExpression": Key("PK").eq(_user(user)) & Key("SK").begins_with(prefix),
            "ConsistentRead": True,
        }
        page = self.table.query(**query)
        items = page["Items"]
        while "LastEvaluatedKey" in page:
            page = self.table.query(**query, ExclusiveStartKey=page["LastEvaluatedKey"])
            items += page["Items"]
        return items

    def _write_together(self, *writes: dict[str, dict[str, Any]]) -> bool:
        """Make all the writes or none. Returns False if one of their conditions did not hold."""
        named = [
            {kind: {**write, "TableName": self.table.name}}
            for each in writes
            for kind, write in each.items()
        ]
        try:
            self.table.meta.client.transact_write_items(TransactItems=named)
        except ClientError as error:
            reasons = {
                reason.get("Code") for reason in error.response.get("CancellationReasons", [])
            }
            if "ConditionalCheckFailed" in reasons:
                return False
            raise
        return True


def _quote(item: dict[str, Any]) -> pick.Quote:
    return {
        "id": item["SK"].removeprefix("QUOTE#"),
        "text": item["text"],
        "short": pick.shorten(item["text"]),
        "author": item["author"],
        "source": item["source"],
        "tags": item["tags"],
    }
