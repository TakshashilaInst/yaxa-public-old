"""Several programmes and cohorts at once: GCPP common modules, PGP terms, capsule courses, cohort
stages, the "Working on" switch, this week across cohorts, and Claude budgets per cohort."""

from __future__ import annotations

import asyncio
from datetime import date, datetime, timedelta
from pathlib import Path
import time
from types import SimpleNamespace

from fastapi import HTTPException
import pytest

from deeptutor.services.llm.usage_ledger import record_call
from deeptutor.yaxa import api, board, catalog, community, health, schedule, store, team
from deeptutor.yaxa.schedule import IST, Cohort, Session


@pytest.fixture(autouse=True)
def _tmp_home(tmp_path: Path, monkeypatch: pytest.MonkeyPatch):
    monkeypatch.setenv("DEEPTUTOR_HOME", str(tmp_path))
    catalog.get_catalog(fresh=True)
    yield
    catalog.get_catalog(fresh=True)


TODAY = datetime.now(IST).date()


def _day(n: int) -> str:
    return (TODAY + timedelta(days=n)).isoformat()


def _cohort(code: str, programme: str, start: int, sessions: list[Session] | None = None, **kw) -> Cohort:
    c = Cohort(code=code, programme=programme, start=_day(start), join_code=code.lower() + "x", sessions=sessions or [], **kw)
    schedule.save_cohort(c)
    return c


def _user(uid: str, role: str = "student", enrol: list[tuple[str, str | None, str]] | None = None, **kw) -> store.YaxaUser:
    u = store.load_user(uid).model_copy(update={"role": role, **kw})
    u.enrolments = [store.Enrolment(programme=p, track=t, cohort=c) for p, t, c in (enrol or [])]
    store.save_user(u)
    return u


def _as(monkeypatch, uid: str, admin: bool = False):
    me = lambda: (SimpleNamespace(id=uid, is_admin=admin, username=uid), store.load_user(uid))  # noqa: E731
    for mod in (api, schedule, community):
        monkeypatch.setattr(mod, "_me", me)


# ------------------------------------------------------------------ content
def test_gcpp_common_modules_are_listed_once_and_reach_every_track():
    gcpp = catalog.get_catalog().programme("GCPP")
    assert gcpp.core == ["GCPP-Fundamentals", "GCPP-ER1", "GCPP-COMM"]
    assert gcpp.weeks == 12
    for t in gcpp.tracks:
        assert t.core == gcpp.core
        assert t.specialisation and not set(t.specialisation) & set(gcpp.core)
    assert gcpp.module_codes("TP")[:3] == gcpp.core


def test_pgp_is_grouped_by_terms_with_placeholder_modules():
    cat = catalog.get_catalog()
    pgp = cat.programme("PGP")
    assert pgp.weeks == 48
    assert [t.code for t in pgp.terms] == ["T1", "T2", "T3"]
    assert "PP231" in pgp.terms[0].modules and "PP233" in pgp.terms[1].modules
    assert set(pgp.module_codes()) == {m for t in pgp.terms for m in t.modules}
    micro = cat.modules["PP231"]
    assert micro.available and micro.units[0].id == "PP231-LU01"
    new = [u.id for m in cat.modules.values() if m.code.startswith(("PP", "ECC-")) for u in m.units]
    others = {u.id for m in cat.modules.values() if not m.code.startswith(("PP", "ECC-")) for u in m.units}
    assert len(new) == len(set(new)) and not set(new) & others, "new unit ids must be unique"


def test_capsule_courses_are_small_programmes_of_their_own():
    cat = catalog.get_catalog()
    cdne = cat.programme("CAPSULE-CDNE")
    assert cdne and cdne.weeks == 4 and cdne.module_codes() == ["ECC-CDNE"]
    assert cat.programme("CAPSULE-PF")  # existing enrolments keep working


def test_programme_view_shows_terms():
    view = api._programme_view(catalog.get_catalog(), catalog.get_catalog().programme("PGP"))
    assert [t["name"] for t in view["terms"]][0].startswith("Term 1")
    assert view["terms"][0]["modules"][0]["code"] == "PP221"


# ------------------------------------------------------------------ stages and labels
def test_cohort_label_and_stage():
    up = _cohort("GCPP-47", "GCPP", 30)
    run = _cohort("GCPP-46", "GCPP", -10)
    old = _cohort("GCPP-45", "GCPP", -200)
    shut = _cohort("PGP-9", "PGP", -10, closed=True)
    assert schedule.label(run) == "GCPP 46"
    assert schedule.label(run.model_copy(update={"name": "Forty-six"})) == "Forty-six"
    assert schedule.stage(up) == "upcoming"
    assert schedule.stage(run) == "running"
    assert schedule.stage(old) == "closed"  # start + 12 weeks is long past
    assert schedule.stage(shut) == "closed"


def test_end_date_comes_from_the_last_session_when_there_is_one():
    c = _cohort("CDNE-2", "CAPSULE-CDNE", -40, sessions=[Session(code="ECC-CDNE-W1", date=_day(-5))])
    assert schedule.end_date(c) == date.fromisoformat(_day(-5))
    assert schedule.stage(c) == "closed"
    c2 = _cohort("CDNE-3", "CAPSULE-CDNE", -40, end=_day(3))
    assert schedule.stage(c2) == "running"


# ------------------------------------------------------------------ the switch
def test_programme_team_sees_every_cohort_not_closed_running_first():
    _cohort("GCPP-47", "GCPP", 30)
    _cohort("GCPP-46", "GCPP", -10)
    _cohort("PGP-10", "PGP", -150)
    _cohort("GCPP-45", "GCPP", -200)
    u = _user("prog", "programme")
    rows = schedule.my_cohorts(SimpleNamespace(id="prog", is_admin=False), u)
    assert [r["code"] for r in rows] == ["PGP-10", "GCPP-46", "GCPP-47"]
    assert rows[-1]["stage"] == "upcoming" and rows[1]["label"] == "GCPP 46"


def test_faculty_see_the_cohorts_they_teach_in(monkeypatch):
    _cohort("GCPP-46", "GCPP", -10)
    _cohort("PGP-10", "PGP", -150)
    monkeypatch.setattr(team, "roster", lambda: {"PP231": ["Anupam Manur"], "GCPP-ER1": ["Someone Else"]})
    u = _user("anupam", "faculty", faculty_name="Anupam Manur")
    rows = schedule.my_cohorts(SimpleNamespace(id="anupam", is_admin=False), u)
    assert [r["code"] for r in rows] == ["PGP-10"]


def test_faculty_who_host_a_session_see_that_cohort(monkeypatch):
    _cohort("GCPP-46", "GCPP", -10, sessions=[Session(code="CP12", date=_day(2), host="Anupam Manur")])
    monkeypatch.setattr(team, "roster", lambda: {})
    u = _user("anupam", "faculty", faculty_name="Anupam Manur")
    assert [r["code"] for r in schedule.my_cohorts(SimpleNamespace(id="anupam", is_admin=False), u)] == ["GCPP-46"]


def test_student_switch_lists_their_cohorts_and_remembers_the_choice(monkeypatch):
    _cohort("PGP-10", "PGP", -150)
    _cohort("CDNE-2", "CAPSULE-CDNE", -3)
    _user("s1", enrol=[("PGP", None, "PGP-10"), ("CAPSULE-CDNE", None, "CDNE-2")])
    _as(monkeypatch, "s1")
    me = asyncio.run(api.me(SimpleNamespace(cookies={})))
    assert {r["code"] for r in me["cohorts"]} == {"PGP-10", "CDNE-2"}
    assert schedule.learner_cohort(store.load_user("s1")).code == "PGP-10"
    asyncio.run(schedule.set_current_cohort(schedule.CurrentBody(code="CDNE-2")))
    assert store.load_user("s1").current_cohort == "CDNE-2"
    assert schedule.learner_cohort(store.load_user("s1")).code == "CDNE-2"
    with pytest.raises(HTTPException) as e:
        asyncio.run(schedule.set_current_cohort(schedule.CurrentBody(code="GCPP-46")))
    assert e.value.status_code == 400


def test_staff_board_opens_the_cohort_they_are_working_on(monkeypatch):
    _cohort("GCPP-46", "GCPP", -10)
    _cohort("PGP-10", "PGP", -150)
    _user("prog", "programme", current_cohort="GCPP-46")
    _as(monkeypatch, "prog")
    assert community.viewer().cohort.code == "GCPP-46"
    assert community.viewer("PGP-10").cohort.code == "PGP-10"  # an explicit choice still wins


def test_board_returns_the_programme_tracks_for_the_staff_filter(monkeypatch):
    _cohort("GCPP-46", "GCPP", -10)
    _user("prog", "programme", current_cohort="GCPP-46")
    _as(monkeypatch, "prog")
    got = asyncio.run(board.board())
    assert [t["code"] for t in got["tracks"]] == ["APP", "TP", "DFA"]


# ------------------------------------------------------------------ this week across cohorts
def test_this_week_lists_a_faculty_members_sessions_across_cohorts(monkeypatch):
    _cohort("GCPP-46", "GCPP", -10, sessions=[Session(code="CP12", date=_day(2), time="09:30", host="Ameya Naik"),
                                              Session(code="CP22", date=_day(2), time="11:30", host="Sarthak Pradhan")])
    _cohort("PGP-10", "PGP", -150, sessions=[Session(code="PP233-LU01", date=_day(3), time="14:00", host="Anupam Manur"),
                                             Session(code="PP233-LU02", date=_day(20), time="14:00", host="Anupam Manur")])
    _cohort("CDNE-2", "CAPSULE-CDNE", -3, sessions=[Session(code="ECC-CDNE-W1", date=_day(1), time="10:00", host="Anupam Manur")])
    monkeypatch.setattr(team, "roster", lambda: {"PP233": ["Anupam Manur"]})
    _user("anupam", "faculty", faculty_name="Anupam Manur")
    _as(monkeypatch, "anupam")
    rows = asyncio.run(schedule.my_week_across())["sessions"]
    got = [(r["cohort_label"], r["code"]) for r in rows]
    # his PGP module, and the capsule session he hosts; not GCPP sessions others teach and host
    assert got == [("CDNE 2", "ECC-CDNE-W1"), ("PGP 10", "PP233-LU01")]
    assert rows[-1]["module_title"] and rows[-1]["starts_at"].startswith(_day(3))


def test_this_week_for_the_programme_team_shows_everything_and_tags_tracks(monkeypatch):
    _cohort("GCPP-46", "GCPP", -10, sessions=[Session(code="CP12", date=_day(1), time="09:30")])
    _user("prog", "programme")
    _as(monkeypatch, "prog")
    rows = asyncio.run(schedule.my_week_across())["sessions"]
    assert rows and rows[0]["cohort"] == "GCPP-46"
    assert rows[0]["tracks"] in ("All tracks", "APP", "TP", "DFA")


def test_this_week_is_for_staff_only(monkeypatch):
    _user("s1")
    _as(monkeypatch, "s1")
    with pytest.raises(HTTPException) as e:
        asyncio.run(schedule.my_week_across())
    assert e.value.status_code == 403


# ------------------------------------------------------------------ budget per cohort
def _call(tmp_path: Path, owner: str, when: float, usd_out: float) -> None:
    root = tmp_path / "data" / f"users/{owner}/user"
    record_call(root / "usage.sqlite3",
                {"call_id": f"{owner}-{when}", "model": "claude-sonnet-5-5", "prompt_tokens": 0,
                 "completion_tokens": int(usd_out * 100_000), "total_tokens": 0, "estimated": False, "status": "completed"},
                started_at=when, source="yaxa:chat")


def test_each_cohort_is_measured_against_its_own_budget(tmp_path):
    _cohort("GCPP-46", "GCPP", -9)
    _cohort("PGP-10", "PGP", -150)
    _user("g1", enrol=[("GCPP", "TP", "GCPP-46")])
    _user("p1", enrol=[("PGP", None, "PGP-10")])
    health.save_settings(health.Settings(inr_per_usd=100.0, cohort_budgets={
        "GCPP-46": health.CohortBudget(budget_inr=10_000, budget_days=100),
        "PGP-10": health.CohortBudget(budget_inr=100_000, budget_days=336)}))
    now = time.time()
    for d in range(10):  # ₹500 a day in GCPP 46: on course for ₹50,000 against ₹10,000
        _call(tmp_path, "g1", now - d * 86400 - 60, 5.0)
    _call(tmp_path, "p1", now - 60, 1.0)
    sp = health.spend(now)
    rows = {r["cohort"]: r for r in sp["by_cohort"]}
    assert rows["GCPP-46"]["spent_inr"] == pytest.approx(5000)
    assert rows["GCPP-46"]["status"] == "bad"
    assert rows["PGP-10"]["spent_inr"] == pytest.approx(100) and rows["PGP-10"]["status"] == "ok"
    assert rows["GCPP-46"]["label"] == "GCPP 46"
    items = health.budget_items(sp)
    assert items[0]["key"] == "budget"  # the overall budget stays first
    assert {i["key"] for i in items[1:]} == {"budget:GCPP-46", "budget:PGP-10"}
    assert next(i for i in items if i["key"] == "budget:GCPP-46")["status"] == "bad"


def test_a_budget_can_be_set_before_the_cohort_is_created(monkeypatch):
    _user("prog", "programme")
    monkeypatch.setattr(health, "_me", lambda: (SimpleNamespace(id="prog", is_admin=False), store.load_user("prog")))
    body = health.Settings(cohort_budgets={"GCPP-46": health.CohortBudget(budget_inr=120_000, budget_days=100)})
    asyncio.run(health.put_settings(body))
    assert "GCPP-46" in health.load_settings().cohort_budgets
    with pytest.raises(HTTPException) as e:
        asyncio.run(health.put_settings(health.Settings(cohort_budgets={"gcpp 46": health.CohortBudget(budget_inr=1, budget_days=1)})))
    assert e.value.status_code == 422


def test_calendar_and_email_links_follow_the_site_address_setting(monkeypatch):
    import importlib

    from deeptutor.yaxa import announcements, feed
    monkeypatch.setenv("YAXA_SITE_URL", "https://yaxa.example.org")
    try:
        importlib.reload(announcements)
        importlib.reload(feed)
        assert feed.SITE == announcements.SITE == "https://yaxa.example.org"
    finally:
        monkeypatch.delenv("YAXA_SITE_URL")
        importlib.reload(announcements)
        importlib.reload(feed)
