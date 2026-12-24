"""Whose chats these are: one folder per portal account.

    instance/                  the owner's (and the only one when run standalone)
    instance/people/<id>/      each other account's

Nothing is shared between folders. Every page and every job is handed one folder
and knows of no other, so nobody's chats show to anyone else.
"""
from __future__ import annotations

import os
import re

OWNER = "owner"
ACCOUNT_ID = re.compile(r"[0-9a-f]{16}")


def folder(base: str, account_id: str) -> str:
    if account_id == OWNER:
        return base
    if not ACCOUNT_ID.fullmatch(account_id or ""):
        raise ValueError("not an account id")
    return os.path.join(base, "people", account_id)
