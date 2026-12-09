"""Health page: the programme team sees trouble coming (budget, model errors, server, disk, email,
backups, unready teaching) and gets an email when something turns red."""

from __future__ import annotations

import asyncio
from datetime import datetime, timedelta, timezone
import os
from pathlib import Path
import time
from types import SimpleNamespace

from fastapi import HTTPException
import pytest

from deeptutor.services.llm.usage_ledger import record_call
from deeptutor.yaxa import catalog, health, store, usage

IST = timezone(timedelta(hours=5, minutes=30))
DAY = 86400


@pytest.fixture(autouse=True)
def _tmp_home(tmp_path: Path, monkeypatch: pytest.MonkeyPatch):
    monkeypatch.setenv("DEEPTUTOR_HOME", str(tmp_path))
    monkeypatch.setenv("YAXA_BACKUP_DIR", str(tmp_path / "backups"))
    catalog.get_catalog(fresh=True)
    yield
    catalog.get_catalog(fresh=True)


def _call(tmp_path: Path, owner: str, when: float, *, usd_out: float = 0.0, status: str = "completed", n: int = 0) -> None:
    """One Sonnet call costing ``usd_out`` dollars (output tokens at $10 per million)."""
    root = tmp_path / "data" / ("user" if owner == "admin" else f"users/{owner}/user")
    record_call(root / "usage.sqlite3",
                {"call_id": f"{owner}-{when}-{n}", "model": "claude-sonnet-5-5", "prompt_tokens": 0,
                 "completion_tokens": int(usd_out * 100_000), "total_tokens": 0, "estimated": False, "status": status},
                started_at=when, source="yaxa:chat")


def _settings(**kw) -> None:
    health.save_settings(health.Settings(**({"budget_inr": 100_000, "budget_days": 100, "inr_per_usd": 100.0} | kw)))


def _item(report: dict, key: str) -> dict:
    return next(i for i in report["items"] if i["key"] == key)


# ------------------------------------------------------------------ budget
def test_budget_is_green_when_on_pace(tmp_path):
    now = time.time()
    _settings(budget_start=datetime.fromtimestamp(now - 10 * DAY, IST).date().isoformat())
    for d in range(10):  # ₹500 a day: ₹50,000 projected over 100 days
        _call(tmp_path, "u1", now - d * DAY - 60, usd_out=5.0)
    s = health.spend(now)
    assert s["spent_inr"] == pytest.approx(5000)
    assert s["projected_inr"] == pytest.approx(50_000, rel=0.15)
    assert s["status"] == "ok"


def test_budget_warns_on_a_recent_surge(tmp_path):
    now = time.time()
    _settings(budget_start=datetime.fromtimestamp(now - 30 * DAY, IST).date().isoformat())
    for d in range(7):  # ₹1,200 a day this week; nothing before: the recent pace counts
        _call(tmp_path, "u1", now - d * DAY - 60, usd_out=12.0)
    s = health.spend(now)
    assert s["pace_inr_per_day"] == pytest.approx(1200, rel=0.01)
    assert s["projected_inr"] == pytest.approx(8400 + 1200 * 69, rel=0.01)  # 91% of the budget
    assert s["status"] == "warn"


def test_budget_red_once_spent(tmp_path):
    now = time.time()
    _settings(budget_inr=1000, budget_start=datetime.fromtimestamp(now - DAY, IST).date().isoformat())
    _call(tmp_path, "u1", now - 60, usd_out=11.0)
    assert health.spend(now)["status"] == "bad"


def test_spend_lists_people_and_features(tmp_path):
    now = time.time()
    _settings(budget_start=datetime.fromtimestamp(now - DAY, IST).date().isoformat())
    store.save_user(store.load_user("u1", display_name="Asha"))
    _call(tmp_path, "u1", now - 60, usd_out=2.0)
    s = health.spend(now)
    assert s["by_user"][0]["name"] == "Asha" and s["by_user"][0]["cost_inr"] == pytest.approx(200)
    assert s["by_feature"][0]["feature"] == "chat"


# ------------------------------------------------------------------ model errors
def test_model_errors_turn_red_when_many_fail(tmp_path):
    now = time.time()
    for n in range(6):
        _call(tmp_path, "u1", now - 600, status="failed", n=n)
    for n in range(20):
        _call(tmp_path, "u1", now - 600, n=100 + n)
    assert health.model_errors(now)["status"] == "bad"


def test_a_few_failures_only_warn(tmp_path):
    now = time.time()
    for n in range(3):
        _call(tmp_path, "u1", now - 600, status="failed", n=n)
    for n in range(200):
        _call(tmp_path, "u1", now - 600, n=100 + n)
    assert health.model_errors(now)["status"] == "warn"


def test_old_failures_do_not_count(tmp_path):
    now = time.time()
    for n in range(9):
        _call(tmp_path, "u1", now - 2 * DAY, status="failed", n=n)
    assert health.model_errors(now)["status"] == "ok"


# ------------------------------------------------------------------ server, disk
def test_server_load_thresholds(monkeypatch):
    monkeypatch.setattr(health, "_cpus", lambda: 2)
    monkeypatch.setattr(health, "_mem_available_fraction", lambda: 0.5)
    monkeypatch.setattr(os, "getloadavg", lambda: (0.0, 0.4, 0.0))
    assert health.server()["status"] == "ok"
    monkeypatch.setattr(os, "getloadavg", lambda: (0.0, 3.4, 0.0))
    assert health.server()["status"] == "bad"
    monkeypatch.setattr(os, "getloadavg", lambda: (0.0, 0.4, 0.0))
    monkeypatch.setattr(health, "_mem_available_fraction", lambda: 0.10)
    assert health.server()["status"] == "warn"


def test_disk_thresholds(monkeypatch):
    usage_of = lambda free: SimpleNamespace(total=100, used=100 - free, free=free)  # noqa: E731
    monkeypatch.setattr(health.shutil, "disk_usage", lambda _p: usage_of(50))
    assert health.disk()["status"] == "ok"
    monkeypatch.setattr(health.shutil, "disk_usage", lambda _p: usage_of(15))
    assert health.disk()["status"] == "warn"
    monkeypatch.setattr(health.shutil, "disk_usage", lambda _p: usage_of(5))
    assert health.disk()["status"] == "bad"


# ------------------------------------------------------------------ email, site, backups
def test_email_red_when_not_set_up(monkeypatch):
    monkeypatch.setattr(health.mailer, "configured", lambda: False)
    assert health.email({})["status"] == "bad"


def test_email_follows_the_last_login_test(monkeypatch):
    monkeypatch.setattr(health.mailer, "configured", lambda: True)
    assert health.email({})["status"] == "warn"  # not tested yet
    assert health.email({"email_ok": True, "email_tested_at": time.time()})["status"] == "ok"
    assert health.email({"email_ok": False, "email_tested_at": time.time()})["status"] == "bad"


def test_site_red_after_two_failed_probes():
    assert health.site({"site_fails": 1})["status"] == "ok"
    assert health.site({"site_fails": 2})["status"] == "bad"


def test_backups(tmp_path):
    now = time.time()
    assert health.backups(now)["status"] == "bad"  # none yet
    folder = tmp_path / "backups"
    folder.mkdir()
    f = folder / "yaxa-data-2026-12-09.tar.gz"
    f.write_bytes(b"x")
    os.utime(f, (now - 3600, now - 3600))
    assert health.backups(now)["status"] == "ok"
    os.utime(f, (now - 48 * 3600, now - 48 * 3600))
    assert health.backups(now)["status"] == "warn"
    os.utime(f, (now - 80 * 3600, now - 80 * 3600))
    assert health.backups(now)["status"] == "bad"


# ------------------------------------------------------------------ access
def test_page_is_for_admins_and_the_programme_team(monkeypatch):
    store.save_user(store.load_user("prog").model_copy(update={"role": "programme"}))
    store.save_user(store.load_user("fac").model_copy(update={"role": "faculty"}))
    monkeypatch.setattr(health, "_live_checks", lambda now, state: [])
    monkeypatch.setattr(health, "_me", lambda: (SimpleNamespace(id="prog", is_admin=False), store.load_user("prog")))
    assert "items" in asyncio.run(health.get_health())
    monkeypatch.setattr(health, "_me", lambda: (SimpleNamespace(id="fac", is_admin=False), store.load_user("fac")))
    with pytest.raises(HTTPException) as e:
        asyncio.run(health.get_health())
    assert e.value.status_code == 403


def test_programme_team_can_change_the_budget(monkeypatch):
    store.save_user(store.load_user("prog").model_copy(update={"role": "programme"}))
    monkeypatch.setattr(health, "_me", lambda: (SimpleNamespace(id="prog", is_admin=False), store.load_user("prog")))
    asyncio.run(health.put_settings(health.Settings(budget_inr=150_000, budget_days=90, inr_per_usd=90.0)))
    assert health.load_settings().budget_inr == 150_000


def test_programme_team_can_see_usage_per_person(monkeypatch):
    store.save_user(store.load_user("prog").model_copy(update={"role": "programme"}))
    monkeypatch.setattr(usage, "_me", lambda: (SimpleNamespace(id="prog", is_admin=False), store.load_user("prog")))
    assert "by_user" in asyncio.run(usage.get_usage())


# ------------------------------------------------------------------ alerts
def _bad(key: str) -> dict:
    return {"key": key, "title": key.title(), "status": "bad", "value": "x", "action": "fix it"}


def test_alert_sent_when_a_check_turns_red_and_not_repeated_within_12h():
    now = time.time()
    state: dict = {}
    first = health.alerts([_bad("disk")], state, now)
    assert len(first) == 1 and "Disk" in first[0]["subject"]
    assert health.alerts([_bad("disk")], state, now + 3600) == []
    assert len(health.alerts([_bad("disk")], state, now + 13 * 3600)) == 1


def test_recovery_is_announced_once():
    now = time.time()
    state: dict = {}
    health.alerts([_bad("disk")], state, now)
    ok = {"key": "disk", "title": "Disk", "status": "ok", "value": "fine", "action": ""}
    back = health.alerts([ok], state, now + 60)
    assert len(back) == 1 and "back to normal" in back[0]["subject"].lower()
    assert health.alerts([ok], state, now + 120) == []


def test_check_run_probes_and_emails_the_alert_list(monkeypatch):
    sent = []
    _settings(alert_to=["ops@example.org"])
    monkeypatch.setattr(health, "_probe_site", lambda: False)
    monkeypatch.setattr(health, "_test_smtp", lambda: True)
    monkeypatch.setattr(health.mailer, "configured", lambda: True)
    monkeypatch.setattr(health.mailer, "send", lambda to, s, t: sent.append((to, s)))
    now = time.time()
    health.run_check(now)
    health.run_check(now + 600)  # second failed probe: the site turns red
    assert any("Site" in s and to == "ops@example.org" for to, s in sent)
