"""Forgot password: email a one-time link, then set a new password with it.

Mounted at /api/yaxa-public (no login, since the person can't sign in).

- POST /password/forgot {email}: always answers {"ok": true}, whether or not the
  email has a login, so the form can't be used to find out who has an account.
  When it does (and the account isn't disabled), Yaxa emails a link to
  /login/reset?token=... that works once, for an hour. At most three emails per
  person an hour; asking again replaces the older link.
- POST /password/reset {token, password}: sets the new password, keeping the
  account's id, role and preset.

Only a SHA-256 hash of each token is stored, in <data>/yaxa/password_resets.json.
"""

from __future__ import annotations

import hashlib
import logging
import secrets
import threading
import time

from fastapi import APIRouter, BackgroundTasks, HTTPException
from pydantic import BaseModel, Field

from . import mailer, store
from .announcements import SITE

logger = logging.getLogger(__name__)
router = APIRouter()

TTL = 3600  # seconds a link stays valid
MAX_PER_HOUR = 3  # emails per person per hour
_LOCK = threading.Lock()


class ForgotBody(BaseModel):
    email: str = Field(min_length=3, max_length=254)


class ResetBody(BaseModel):
    token: str = Field(min_length=20, max_length=200)
    password: str = Field(min_length=8, max_length=128)


def _now() -> float:
    return time.time()


def _path():
    return store.yaxa_root() / "password_resets.json"


def _digest(token: str) -> str:
    return hashlib.sha256(token.encode()).hexdigest()


def _load(now: float) -> dict:
    """{"tokens": {digest: {user, expires}}, "sent": {user: [times]}}, with stale entries dropped."""
    data = store._read_json(_path()) or {}
    tokens = {d: t for d, t in (data.get("tokens") or {}).items() if t.get("expires", 0) > now}
    sent = {u: [s for s in times if s > now - 3600] for u, times in (data.get("sent") or {}).items()}
    return {"tokens": tokens, "sent": {u: t for u, t in sent.items() if t}}


def _mail(to: str, link: str) -> None:
    body = ("Hello,\n\nSomeone (hopefully you) asked to reset your Yaxa password.\n\n"
            f"Choose a new password here (the link works once, for one hour):\n{link}\n\n"
            "If you didn't ask for this, ignore this email; your password stays the same.\n\n— Takshashila\n")
    try:
        mailer.send(to, "Reset your Yaxa password", body)
    except Exception:  # the person sees "check your email" either way; log for the team
        logger.exception("password reset email to %s failed", to)


@router.post("/password/forgot")
async def forgot(body: ForgotBody, tasks: BackgroundTasks) -> dict:
    from deeptutor.multi_user.identity import load_users

    email = body.email.strip().lower()
    users = load_users()
    record = users.get(email)
    if not record or record.get("disabled") or "@" not in email or not mailer.configured():
        return {"ok": True}
    now = _now()
    token = secrets.token_urlsafe(32)
    with _LOCK:
        data = _load(now)
        if len(data["sent"].get(email, [])) >= MAX_PER_HOUR:
            return {"ok": True}
        data["tokens"] = {d: t for d, t in data["tokens"].items() if t["user"] != email}
        data["tokens"][_digest(token)] = {"user": email, "expires": now + TTL}
        data["sent"].setdefault(email, []).append(now)
        store._write_json(_path(), data)
    # sending takes a few seconds; doing it after the reply keeps the answer
    # equally quick for known and unknown emails
    tasks.add_task(_mail, email, f"{SITE}/login/reset?token={token}")
    return {"ok": True}


@router.post("/password/reset")
async def reset(body: ResetBody) -> dict:
    from deeptutor.multi_user.identity import load_users, save_user
    from deeptutor.services.auth import hash_password

    now = _now()
    with _LOCK:
        data = _load(now)
        entry = data["tokens"].pop(_digest(body.token), None)
        if not entry:
            raise HTTPException(400, "This link has expired or was already used. Ask for a new one.")
        user = entry["user"]
        record = load_users().get(user)
        if not record or record.get("disabled"):
            store._write_json(_path(), data)
            raise HTTPException(400, "This account can't be reset. Write to the programme team.")
        save_user(user, hash_password(body.password), role=record.get("role", "user"),
                  preset=record.get("preset", "standard"))
        store._write_json(_path(), data)
    logger.info("password reset for %s", user)
    return {"ok": True}
