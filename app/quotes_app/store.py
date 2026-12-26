"""Everything the app keeps in DynamoDB.

One table holds every kind of item. PK groups what is read together and SK tells items apart:

    PK               SK           What it is
    USER#<user>      PROFILE      time zone, widget token and number of quotes
    USER#<user>      QUOTE#<id>   one quote; ids sort by when the quote was added
    USER#<user>      DAY#<date>   the quote of that quote day, and the ones rerolled away from it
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
from quotes_app.entry import Entry

MAX_QUOTES = 500
# A transaction takes up to 100 writes, and one of them is the profile's quote count.
QUOTES_PER_WRITE = 99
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

    def add_quotes(self, user: str, entries: list[Entry]) -> None:
        now = time.time_ns()
        for start in range(0, len(entries), QUOTES_PER_WRITE):
            batch = entries[start : start + QUOTES_PER_WRITE]
            puts = [
                {
                    "Put": {
                        "Item": {
                            "PK": _user(user),
                            "SK": f"QUOTE#{now + start + index:020d}-{secrets.token_hex(3)}",
                            **_fields(entry),
                        }
                    }
                }
                for index, entry in enumerate(batch)
            ]
            added = self._write_together(
                {
                    "Update": {
                        "Key": {"PK": _user(user), "SK": "PROFILE"},
                        "UpdateExpression": "ADD quote_count :added",
                        "ConditionExpression": "quote_count <= :room",
                        "ExpressionAttributeValues": {
                            ":added": len(batch),
                            ":room": MAX_QUOTES - len(batch),
                        },
                    }
                },
                *puts,
            )
            if not added:
                raise TooManyQuotesError

    def edit_quote(self, user: str, quote_id: str, entry: Entry) -> None:
        """Change a quote, unless it has been deleted in the meantime."""
        self._write_together(
            {
                "Put": {
                    "Item": {"PK": _user(user), "SK": f"QUOTE#{quote_id}", **_fields(entry)},
                    "ConditionExpression": "attribute_exists(PK)",
                }
            }
        )

    def quote(self, user: str, quote_id: str) -> pick.Quote | None:
        item = self._get({"PK": _user(user), "SK": f"QUOTE#{quote_id}"})
        return _quote(item) if item else None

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
        """The quote of a quote day, picked the first time anything asks for it."""
        day = self._get({"PK": _user(user), "SK": f"DAY#{date}"})
        quote = self.quote(user, day["quote"]) if day else None
        return quote or self._pick(user, date, reroll=False)

    def reroll(self, user: str, date: str) -> None:
        self._pick(user, date, reroll=True)

    def _pick(self, user: str, date: str, *, reroll: bool) -> pick.Quote | None:
        quotes = self.quotes(user)
        if not quotes:
            return None
        history: list[pick.HistoryEntry] = [
            {
                "date": item["SK"].removeprefix("DAY#"),
                "id": item["quote"],
                "author": "",
                "short": "",
                "skipped": item["skipped"],
            }
            for item in self._items(user, "DAY#")
        ]
        # The pick depends only on the date, the quotes and the history, so two devices asking at
        # the same moment choose the same quote and either write can win.
        quote, skipped = pick.pick(quotes, history, date, reroll=reroll)
        self.table.put_item(
            Item={
                "PK": _user(user),
                "SK": f"DAY#{date}",
                "quote": quote["id"],
                "skipped": skipped,
            }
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


def _fields(entry: Entry) -> dict[str, Any]:
    return {
        "text": entry.text,
        "author": entry.author,
        "source": entry.source,
        "tags": entry.tags,
    }


def _quote(item: dict[str, Any]) -> pick.Quote:
    return {
        "id": item["SK"].removeprefix("QUOTE#"),
        "text": item["text"],
        "short": pick.shorten(item["text"]),
        "author": item["author"],
        "source": item["source"],
        "tags": item["tags"],
    }
