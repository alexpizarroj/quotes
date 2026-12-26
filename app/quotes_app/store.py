"""Everything the app keeps in DynamoDB.

One table holds every kind of item. PK groups what is read together and SK tells items apart:

    PK               SK        What it is
    ACCOUNT#<id>     ACCOUNT   the email address of an account
    SESSION#<hash>   SESSION   a signed-in browser; DynamoDB removes it once `expires` passes
"""

import hashlib
import secrets
import time
from typing import Any

SESSION_SECONDS = 30 * 24 * 60 * 60


def _account_key(account_id: str) -> dict[str, str]:
    return {"PK": f"ACCOUNT#{account_id}", "SK": "ACCOUNT"}


def _session_key(token: str) -> dict[str, str]:
    # Only a hash is stored, so reading the table is not enough to sign in as someone.
    return {"PK": f"SESSION#{hashlib.sha256(token.encode()).hexdigest()}", "SK": "SESSION"}


class Store:
    def __init__(self, table: Any) -> None:  # noqa: ANN401 - boto3 builds its classes at runtime
        self.table = table

    # Accounts

    def save_account(self, account_id: str, email: str) -> None:
        """Create the account, or update its email address if the person already has one."""
        self.table.update_item(
            Key=_account_key(account_id),
            UpdateExpression="SET email = :email",
            ExpressionAttributeValues={":email": email},
        )

    def email(self, account_id: str) -> str | None:
        item = self._get(_account_key(account_id))
        return item["email"] if item else None

    # Sessions

    def start_session(self, account_id: str) -> str:
        token = secrets.token_urlsafe(32)
        expires = int(time.time()) + SESSION_SECONDS
        self.table.put_item(
            Item={**_session_key(token), "account_id": account_id, "expires": expires}
        )
        return token

    def session_account(self, token: str) -> str | None:
        item = self._get(_session_key(token))
        # DynamoDB can take days to remove an expired item, so the time is checked here too.
        if item is None or item["expires"] < time.time():
            return None
        return item["account_id"]

    def end_session(self, token: str) -> None:
        self.table.delete_item(Key=_session_key(token))

    def _get(self, key: dict[str, str]) -> dict[str, Any] | None:
        # A consistent read, so a page loaded right after a change always shows it.
        return self.table.get_item(Key=key, ConsistentRead=True).get("Item")
