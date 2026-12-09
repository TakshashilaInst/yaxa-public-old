"""Forgot password: email a one-time link, then set a new password with it."""

from __future__ import annotations

import asyncio
from pathlib import Path

from fastapi import BackgroundTasks, HTTPException
import pytest

from deeptutor.multi_user import identity
from deeptutor.services.auth import hash_password, verify_password
from deeptutor.yaxa import mailer, password_reset as pr


@pytest.fixture
def sent(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> list[tuple[str, str, str]]:
    monkeypatch.setenv("DEEPTUTOR_HOME", str(tmp_path))
    monkeypatch.setattr(identity, "USERS_FILE", tmp_path / "users.json")
    monkeypatch.setattr(identity, "LEGACY_USERS_FILE", tmp_path / "legacy.json")
    identity.save_user("boss@takshashila.org.in", hash_password("first-pass"), role="admin")
    identity.save_user("sarthak@takshashila.org.in", hash_password("old-pass-123"), role="user")
    out: list[tuple[str, str, str]] = []
    monkeypatch.setattr(mailer, "configured", lambda: True)
    monkeypatch.setattr(mailer, "send", lambda to, subject, text: out.append((to, subject, text)))
    return out


def _ask(email: str) -> dict:
    tasks = BackgroundTasks()
    res = asyncio.run(pr.forgot(pr.ForgotBody(email=email), tasks))
    asyncio.run(tasks())
    return res


def _token(mail: tuple[str, str, str]) -> str:
    line = next(l for l in mail[2].splitlines() if "/login/reset?token=" in l)
    return line.split("token=", 1)[1].strip()


def _hash(user: str) -> str:
    return identity.load_users()[user]["hash"]


def test_forgot_emails_a_link_and_reset_sets_the_password(sent):
    assert _ask(" Sarthak@Takshashila.org.in ") == {"ok": True}
    assert len(sent) == 1 and sent[0][0] == "sarthak@takshashila.org.in"
    assert "old-pass-123" not in sent[0][2]
    before = identity.load_users()["sarthak@takshashila.org.in"]
    asyncio.run(pr.reset(pr.ResetBody(token=_token(sent[0]), password="brand-new-pass")))
    after = identity.load_users()["sarthak@takshashila.org.in"]
    assert verify_password("brand-new-pass", after["hash"])
    assert (after["id"], after["role"], after["preset"]) == (before["id"], before["role"], before["preset"])


def test_unknown_email_gets_the_same_answer_and_no_mail(sent):
    assert _ask("nobody@example.com") == {"ok": True}
    assert sent == []


def test_link_works_once(sent):
    _ask("sarthak@takshashila.org.in")
    token = _token(sent[0])
    asyncio.run(pr.reset(pr.ResetBody(token=token, password="brand-new-pass")))
    with pytest.raises(HTTPException) as e:
        asyncio.run(pr.reset(pr.ResetBody(token=token, password="another-pass-1")))
    assert e.value.status_code == 400
    assert verify_password("brand-new-pass", _hash("sarthak@takshashila.org.in"))


def test_link_expires_after_an_hour(sent, monkeypatch):
    _ask("sarthak@takshashila.org.in")
    real = pr._now()
    monkeypatch.setattr(pr, "_now", lambda: real + 3601)
    with pytest.raises(HTTPException) as e:
        asyncio.run(pr.reset(pr.ResetBody(token=_token(sent[0]), password="brand-new-pass")))
    assert e.value.status_code == 400
    assert verify_password("old-pass-123", _hash("sarthak@takshashila.org.in"))


def test_wrong_token_and_short_password_rejected(sent):
    with pytest.raises(HTTPException):
        asyncio.run(pr.reset(pr.ResetBody(token="x" * 43, password="brand-new-pass")))
    with pytest.raises(ValueError):
        pr.ResetBody(token="x" * 43, password="short")


def test_newest_link_replaces_older_ones(sent):
    _ask("sarthak@takshashila.org.in")
    _ask("sarthak@takshashila.org.in")
    old, new = _token(sent[0]), _token(sent[1])
    with pytest.raises(HTTPException):
        asyncio.run(pr.reset(pr.ResetBody(token=old, password="brand-new-pass")))
    asyncio.run(pr.reset(pr.ResetBody(token=new, password="brand-new-pass")))


def test_at_most_three_mails_an_hour_per_person(sent):
    for _ in range(5):
        assert _ask("sarthak@takshashila.org.in") == {"ok": True}
    assert len(sent) == 3


def test_disabled_account_gets_no_mail(sent):
    users = identity.load_users()
    users["sarthak@takshashila.org.in"]["disabled"] = True
    identity._write_users(users)
    _ask("sarthak@takshashila.org.in")
    assert sent == []


def test_admin_role_survives_reset(sent):
    _ask("boss@takshashila.org.in")
    asyncio.run(pr.reset(pr.ResetBody(token=_token(sent[0]), password="brand-new-pass")))
    assert identity.load_users()["boss@takshashila.org.in"]["role"] == "admin"


def test_tokens_stored_only_as_hashes(sent):
    _ask("sarthak@takshashila.org.in")
    assert _token(sent[0]) not in pr._path().read_text()
