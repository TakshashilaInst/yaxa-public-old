"""Health page for admins and the programme team: what could go wrong this week, before a student notices.

One row per check, each "ok" / "warn" / "bad", with a plain sentence on what to do. Checks: Claude
spending against the budget, failed Claude calls, server load, disk space, email, the site being up,
backups, and teaching that is not ready for the coming week.

A systemd timer runs ``python -m deeptutor.yaxa.health check`` every 10 minutes. It probes the site,
tests the email login once a day, saves what it saw in ``<yaxa>/health/state.json``, and emails the
alert list when a check turns red (again at most every 12 hours while it stays red, and once when it
recovers). Spending figures are estimates from the usage ledger, not Anthropic's invoice.
"""

from __future__ import annotations

from collections import defaultdict
from datetime import date, datetime, timedelta, timezone
import logging
import os
from pathlib import Path
import shutil
import smtplib
import sys
import time
from typing import Any
import urllib.request

from fastapi import APIRouter, HTTPException
from pydantic import BaseModel, Field

from . import mailer, store, usage
from .access import _manager, _me
from .announcements import SITE

log = logging.getLogger(__name__)
router = APIRouter()
IST = timezone(timedelta(hours=5, minutes=30))
DAY = 86400
REPEAT_AFTER = 12 * 3600  # re-send an alert for a check that stays red
SMTP_TEST_EVERY = DAY
SITE_URLS = ("http://127.0.0.1:8011/", "http://127.0.0.1:3792/login")  # backend, frontend
STARTED = time.time()  # when this server process started


class CohortBudget(BaseModel):
    budget_inr: float = Field(gt=0)
    budget_days: int = Field(gt=0, le=1000)  # counted from the cohort's start


class Settings(BaseModel):
    budget_inr: float = Field(120_000, gt=0)  # Claude budget for everything Yaxa runs
    budget_days: int = Field(100, gt=0, le=1000)
    budget_start: str = ""  # ISO date; empty: the earliest start of an open cohort
    inr_per_usd: float = Field(88.0, gt=0)
    alert_to: list[str] = Field(default_factory=list)  # extra addresses for alerts
    cohort_budgets: dict[str, CohortBudget] = Field(default_factory=dict)  # cohort code -> its own budget


# ------------------------------------------------------------------ storage
def _dir() -> Path:
    return store.yaxa_root() / "health"


def load_settings() -> Settings:
    return Settings(**(store._read_json(_dir() / "settings.json") or {}))


def save_settings(s: Settings) -> None:
    store._write_json(_dir() / "settings.json", s.model_dump())


def load_state() -> dict[str, Any]:
    return store._read_json(_dir() / "state.json") or {}


def save_state(state: dict[str, Any]) -> None:
    store._write_json(_dir() / "state.json", state)


def _item(key: str, title: str, status: str, value: str, action: str = "") -> dict[str, Any]:
    return {"key": key, "title": title, "status": status, "value": value, "action": action if status != "ok" else ""}


def _rupees(x: float) -> str:
    """₹1,23,456 (Indian grouping)."""
    n = int(round(x))
    s = str(abs(n))
    if len(s) > 3:
        head, tail = s[:-3], s[-3:]
        groups = []
        while len(head) > 2:
            groups.insert(0, head[-2:])
            head = head[:-2]
        if head:
            groups.insert(0, head)
        s = ",".join(groups + [tail])
    return ("-" if n < 0 else "") + "₹" + s


def _ist_day(ts: float) -> date:
    return datetime.fromtimestamp(ts, IST).date()


def _calls(since: float) -> list[tuple[str, float, str, dict[str, Any]]]:
    """(owner, started_at, source, call) for every model call since ``since``, all accounts."""
    out = []
    for owner, path in usage._ledgers():
        out += [(owner, t, s, c) for t, s, c in usage._rows(path, since)]
    return out


# ------------------------------------------------------------------ budget
def _budget_start(s: Settings, now: float) -> date:
    if s.budget_start:
        return date.fromisoformat(s.budget_start)
    from .schedule import list_cohorts  # late: schedule imports the catalog

    starts = [c.start for c in list_cohorts() if c.start and not c.closed]
    return date.fromisoformat(min(starts)) if starts else _ist_day(now)


def _midnight(d: date) -> float:
    return datetime.combine(d, datetime.min.time(), IST).timestamp()


def _projection(spent: float, week: float, start: date, today: date, budget: float, days: int) -> dict[str, Any]:
    """Where spending is heading: the pace is the faster of the whole-period and the last-7-days rate."""
    elapsed = max((today - start).days + 1, 1)
    days_left = max(days - elapsed, 0)
    pace = max(spent / elapsed, week / min(7, elapsed))
    projected = spent + pace * days_left
    share = projected / budget
    status = "bad" if spent >= budget or share > 1.0 else "warn" if share > 0.85 else "ok"
    return {"status": status, "budget_inr": budget, "budget_days": days, "start": start.isoformat(),
            "day": elapsed, "days_left": days_left, "spent_inr": spent, "pace_inr_per_day": pace,
            "projected_inr": projected, "per_day_budget_inr": budget / days}


def _by_cohort(s: Settings, calls: list[tuple[str, float, str, dict[str, Any]]], now: float) -> list[dict[str, Any]]:
    """Each budgeted cohort that is not closed, against its own budget, for its members' calls."""
    from .schedule import _day_or_none, label, load_cohort, stage  # late: schedule imports the catalog

    members: dict[str, set[str]] = defaultdict(set)  # cohort -> user ids
    for u in store.list_users():
        for e in u.enrolments:
            if e.cohort:
                members[e.cohort].add(u.user_id)
    today = _ist_day(now)
    out = []
    for code, b in s.cohort_budgets.items():
        try:
            c = load_cohort(code)
        except ValueError:
            c = None
        start = _day_or_none(c.start) if c else None
        if not c or not start or stage(c, today) == "closed":
            continue
        spent = week = 0.0
        for owner, t, _source, call in calls:
            if owner in members[code] and t >= _midnight(start):
                inr = usage.cost_usd(call) * s.inr_per_usd
                spent += inr
                if t >= now - 7 * DAY:
                    week += inr
        out.append({"cohort": code, "label": label(c), "members": len(members[code]),
                    **_projection(spent, week, start, today, b.budget_inr, b.budget_days)})
    return sorted(out, key=lambda r: r["label"])


def spend(now: float | None = None) -> dict[str, Any]:
    now = now or time.time()
    s = load_settings()
    start = _budget_start(s, now)
    today = _ist_day(now)
    starts = [start]
    from .schedule import _day_or_none, load_cohort  # late: schedule imports the catalog

    for code in s.cohort_budgets:  # a cohort may have started before the overall budget did
        try:
            c = load_cohort(code)
        except ValueError:
            c = None
        if c and (d := _day_or_none(c.start)):
            starts.append(d)
    calls = _calls(_midnight(min(starts)))
    start_ts = _midnight(start)
    rate = s.inr_per_usd
    spent = today_inr = week = 0.0
    people: dict[str, float] = defaultdict(float)
    features: dict[str, float] = defaultdict(float)
    for owner, t, source, call in calls:
        if t < start_ts:
            continue
        inr = usage.cost_usd(call) * rate
        spent += inr
        people[owner] += inr
        features[usage._feature(source)] += inr
        if _ist_day(t) == today:
            today_inr += inr
        if t >= now - 7 * DAY:
            week += inr
    return {
        **_projection(spent, week, start, today, s.budget_inr, s.budget_days), "today_inr": today_inr,
        "by_cohort": _by_cohort(s, calls, now),
        "by_user": sorted(({"name": usage._name(o), "cost_inr": v} for o, v in people.items()), key=lambda r: -r["cost_inr"]),
        "by_feature": sorted(({"feature": f, "cost_inr": v} for f, v in features.items()), key=lambda r: -r["cost_inr"]),
    }


def _budget_value(sp: dict[str, Any]) -> str:
    return (f"{_rupees(sp['spent_inr'])} of {_rupees(sp['budget_inr'])} spent by day {sp['day']} of {sp['budget_days']}; "
            f"on course for {_rupees(sp['projected_inr'])} ({_rupees(sp['pace_inr_per_day'])} a day, "
            f"budget allows {_rupees(sp['per_day_budget_inr'])})")


AHEAD = ("Spending is running ahead of the budget. Look at who and which feature spend most below, "
         "and tell Pranay; he can lower the daily limit per student or move simple jobs to a cheaper model.")


def budget_items(sp: dict[str, Any]) -> list[dict[str, Any]]:
    """The overall budget, then one row per budgeted cohort."""
    items = [_item("budget", "Claude budget", sp["status"], _budget_value(sp), AHEAD)]
    for r in sp.get("by_cohort", []):
        items.append(_item(f"budget:{r['cohort']}", f"Claude budget: {r['label']}", r["status"],
                           _budget_value(r), AHEAD))
    return items


# ------------------------------------------------------------------ model errors
def model_errors(now: float | None = None) -> dict[str, Any]:
    now = now or time.time()
    calls = _calls(now - DAY)
    failed = sum(1 for *_, c in calls if c.get("status") == "failed")
    share = failed / len(calls) if calls else 0.0
    status = "bad" if failed >= 5 and share >= 0.10 else "warn" if failed >= 3 or (failed and share >= 0.02) else "ok"
    return _item("model", "Claude calls", status,
                 f"{failed} of {len(calls)} calls failed in the last 24 hours" if calls else "No calls in the last 24 hours",
                 "Students may be seeing errors. Check status.anthropic.com; if Anthropic is fine, tell Pranay "
                 "(the key may have hit its limit or run out of credit).")


# ------------------------------------------------------------------ server, disk
def _cpus() -> int:
    return os.cpu_count() or 1


def _mem_available_fraction() -> float:
    info: dict[str, int] = {}
    try:
        for line in Path("/proc/meminfo").read_text().splitlines():
            k, v = line.split(":", 1)
            info[k] = int(v.split()[0])
        return info["MemAvailable"] / info["MemTotal"]
    except (OSError, KeyError, ValueError, ZeroDivisionError):
        return 1.0  # not Linux: nothing to report


def server() -> dict[str, Any]:
    load = os.getloadavg()[1] / _cpus()
    mem = _mem_available_fraction()
    status = "bad" if load >= 1.5 or mem < 0.07 else "warn" if load >= 0.8 or mem < 0.15 else "ok"
    word = "idle" if load < 0.3 else "busy" if load < 0.8 else "strained" if load < 1.5 else "overloaded"
    return _item("server", "Server load", status, f"{word}: {load:.0%} of its processors in use; {mem:.0%} of memory free",
                 "The server is struggling; pages and replies will be slow. If this happens during class, ask "
                 "Pranay to move to a bigger server (a few minutes' downtime).")


def disk() -> dict[str, Any]:
    du = shutil.disk_usage(store.yaxa_root().anchor or "/")
    free = du.free / du.total
    status = "bad" if free < 0.10 else "warn" if free < 0.20 else "ok"
    return _item("disk", "Disk space", status, f"{free:.0%} free ({du.free / 1e9:.0f} GB)",
                 "The disk is filling up. Tell Pranay; old backups and cached files can be cleared, or the disk enlarged.")


# ------------------------------------------------------------------ email, site, backups
def email(state: dict[str, Any]) -> dict[str, Any]:
    if not mailer.configured():
        return _item("email", "Email", "bad", "Not set up",
                     "Yaxa cannot send welcome or weekly emails. Pranay sets it up with gcpadmin@'s app password.")
    if "email_ok" not in state:
        return _item("email", "Email", "warn", "Set up; not tested yet", "The next check (within 10 minutes) tests it.")
    when = datetime.fromtimestamp(state.get("email_tested_at", 0), IST).strftime("%-d %b, %H:%M")
    if state["email_ok"]:
        return _item("email", "Email", "ok", f"Working (tested {when})")
    return _item("email", "Email", "bad", f"Sign-in to Gmail failed ({when})",
                 "Weekly and welcome emails will not go out. gcpadmin@'s app password probably changed: "
                 "make a new one and ask Pranay to save it on the server.")


def site(state: dict[str, Any]) -> dict[str, Any]:
    since = datetime.fromtimestamp(STARTED, IST).strftime("%-d %b, %H:%M")
    if state.get("site_fails", 0) >= 2:
        return _item("site", "Site", "bad", "Not answering", "Students cannot sign in. Tell Pranay at once; "
                     "after an update the site can take up to 15 minutes to come back.")
    return _item("site", "Site", "ok", f"Up (running since {since})")


def _backup_dir() -> Path:
    return Path(os.environ.get("YAXA_BACKUP_DIR", "/home/yaxa/backups"))


def backups(now: float | None = None) -> dict[str, Any]:
    now = now or time.time()
    files = sorted(_backup_dir().glob("yaxa-data-*.tar.gz"), key=lambda p: p.stat().st_mtime) if _backup_dir().is_dir() else []
    if not files:
        return _item("backups", "Backups", "bad", "No backups yet",
                     "If the server's data were lost, students' work would be gone. Ask Pranay to switch on daily backups.")
    age = (now - files[-1].stat().st_mtime) / 3600
    status = "bad" if age > 72 else "warn" if age > 36 else "ok"
    return _item("backups", "Backups", status,
                 f"Last backup {age:.0f} hours ago; {len(files)} kept (on the same server, so not a guard against losing it)",
                 "The daily backup has stopped running. Tell Pranay.")


# ------------------------------------------------------------------ teaching
def teaching(now: float | None = None) -> dict[str, Any]:
    from . import cases, checks, discussion  # late: these import the catalog and model stack
    from .catalog import get_catalog
    from .schedule import list_cohorts

    now = now or time.time()
    today = _ist_day(now)
    end = (today + timedelta(days=7)).isoformat()
    units = {u.id: m.code for m in get_catalog().modules.values() for u in m.units}
    missing: list[str] = []
    waiting = 0
    for c in list_cohorts():
        if c.closed:
            continue
        for s in c.sessions:
            module = units.get(s.code)
            if not module or not today.isoformat() <= s.date < end:
                continue
            chk = checks.load_set(module, s.code)
            gaps = [name for name, ok in (("Learn case", cases.approved_case(module, s.code)),
                                          ("Check", chk and chk.status == "approved")) if not ok]
            if gaps:
                missing.append(f"{s.code} ({' and '.join(gaps)})")
        for f in sorted(discussion._dir(c.code).glob("*.json")):
            for t in store._read_json(f) or []:
                if t.get("hidden") or not discussion._needs_faculty(t):
                    continue
                try:
                    asked = datetime.fromisoformat(t.get("created_at", "")).timestamp()
                except ValueError:
                    continue
                waiting += now - asked > 2 * DAY
    bits = []
    if missing:
        bits.append("Not approved for the coming week: " + ", ".join(sorted(set(missing))))
    if waiting:
        bits.append(f"{waiting} class {'question has' if waiting == 1 else 'questions have'} waited over 2 days for faculty")
    return _item("teaching", "Teaching, next 7 days", "warn" if bits else "ok",
                 "; ".join(bits) or "Every session this week has an approved Learn case and Check; no question waiting",
                 "Remind the faculty concerned: Prepare next week for approvals, Class questions for answers.")


# ------------------------------------------------------------------ the report
def _live_checks(now: float, state: dict[str, Any]) -> list[dict[str, Any]]:
    items = [*budget_items(spend(now)), model_errors(now), server(), disk(), email(state), site(state), backups(now)]
    try:
        items.append(teaching(now))
    except Exception:  # never let one check hide the others
        log.exception("teaching check failed")
    return items


def report(now: float | None = None) -> dict[str, Any]:
    now = now or time.time()
    state = load_state()
    items = _live_checks(now, state)
    return {"items": items, "checked_at": state.get("checked_at"), "settings": load_settings().model_dump()}


@router.get("/status")
async def get_health() -> dict[str, Any]:
    cu, user = _me()
    if not _manager(cu, user):
        raise HTTPException(403, "Only an admin or the programme team can see the health page")
    out = report()
    out["spend"] = spend()
    return out


@router.put("/status/settings")
async def put_settings(body: Settings) -> dict[str, Any]:
    cu, user = _me()
    if not _manager(cu, user):
        raise HTTPException(403, "Only an admin or the programme team can change the budget")
    if body.budget_start:
        try:
            date.fromisoformat(body.budget_start)
        except ValueError as e:
            raise HTTPException(422, "Start date must look like 2027-01-04") from e
    body.alert_to = [a.strip() for a in body.alert_to if "@" in a]
    from .schedule import load_cohort  # late: schedule imports the catalog

    for code in body.cohort_budgets:
        try:
            known = load_cohort(code)
        except ValueError:
            known = None
        if not known:
            raise HTTPException(422, f"No cohort called {code}")
    save_settings(body)
    return body.model_dump()


# ------------------------------------------------------------------ alerts (the timer)
def alerts(items: list[dict[str, Any]], state: dict[str, Any], now: float) -> list[dict[str, str]]:
    """Emails to send for these results; updates ``state['alerted']`` (check key -> when last alerted)."""
    alerted: dict[str, float] = state.setdefault("alerted", {})
    out = []
    for i in items:
        last = alerted.get(i["key"])
        if i["status"] == "bad" and (last is None or now - last >= REPEAT_AFTER):
            alerted[i["key"]] = now
            out.append({"subject": f"[Yaxa] {i['title']}: needs attention",
                        "text": f"{i['title']}: {i['value']}\n\nWhat to do: {i['action']}\n\nHealth page: {SITE}/learn/faculty/health\n\n— Yaxa\n"})
        elif i["status"] != "bad" and last is not None:
            del alerted[i["key"]]
            out.append({"subject": f"[Yaxa] {i['title']}: back to normal",
                        "text": f"{i['title']}: {i['value']}\n\nHealth page: {SITE}/learn/faculty/health\n\n— Yaxa\n"})
    return out


def _alert_list() -> list[str]:
    """Emails of admin and programme-team logins, plus any extra addresses in settings."""
    from deeptutor.services import auth

    found = list(load_settings().alert_to)
    for info in auth.list_users():
        name = info.get("username", "")
        if "@" not in name or info.get("disabled"):
            continue
        if info.get("role") == "admin" or store.load_user(info.get("id") or name).role == "programme":
            found.append(name)
    return sorted({a.lower() for a in found})


def _probe_site() -> bool:
    for url in SITE_URLS:
        try:
            with urllib.request.urlopen(url, timeout=20) as r:  # noqa: S310 - fixed local URLs
                if r.status >= 500:
                    return False
        except Exception:
            return False
    return True


def _test_smtp() -> bool:
    cfg = mailer._config()
    if not cfg:
        return False
    try:
        with smtplib.SMTP(cfg["host"], int(cfg.get("port", 587)), timeout=30) as smtp:
            smtp.starttls()
            if cfg.get("username"):
                smtp.login(cfg["username"], cfg.get("password", ""))
        return True
    except Exception:
        return False


def run_check(now: float | None = None) -> list[dict[str, Any]]:
    now = now or time.time()
    state = load_state()
    state["site_fails"] = 0 if _probe_site() else state.get("site_fails", 0) + 1
    if mailer.configured() and now - state.get("email_tested_at", 0) >= SMTP_TEST_EVERY:
        state["email_ok"] = _test_smtp()
        state["email_tested_at"] = now
    items = _live_checks(now, state)
    to_send = alerts(items, state, now)
    if to_send and mailer.configured() and state.get("email_ok", True):
        for to in _alert_list():
            for m in to_send:
                try:
                    mailer.send(to, m["subject"], m["text"])
                except Exception:
                    log.exception("health alert to %s failed", to)
    state["checked_at"] = now
    state["last"] = {i["key"]: i["status"] for i in items}
    save_state(state)
    return items


if __name__ == "__main__":  # python -m deeptutor.yaxa.health check
    logging.basicConfig(level=logging.INFO)
    if sys.argv[1:] != ["check"]:
        sys.exit("usage: python -m deeptutor.yaxa.health check")
    for i in run_check():
        print(f"{i['status']:4}  {i['title']}: {i['value']}")
