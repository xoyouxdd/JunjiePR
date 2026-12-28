"""Projection isolation and timing boundaries under simultaneous rotation reads."""
from copy import deepcopy

import pytest

from app.rotation import forecast as F, forecast_service as api
from test_rotation_forecast import fixture
from test_rotation_shift_batch import relief_with_preassigned_rest


@pytest.mark.parametrize("at", [795, 805, 809.999])
def test_phone_preview_keeps_the_full_queue_and_never_publishes_a_partial_view(at):
    eng = fixture(now=at)
    for i in range(4):
        eng.P[f"new{i}"].update(state="notyet", start=810, readyAt=None, absences=[])
    eng._read_projection = {}
    initial = deepcopy(eng.d)
    full = F.shift_previews(eng, at)
    assert full
    for pid in reversed(sorted(full)):
        view = api.person_view(eng, eng.P[pid], at, personal=True, single_preview=True)
        assert view["previewAssign"] == full[pid]
        assert "shift_previews" not in eng._read_projection
        view["previewAssign"]["routes"].clear()
        view["absences"].append({"start": 812})
    assert eng.d == initial
    for pid in full:
        assert api.person_view(eng, eng.P[pid], at)["previewAssign"] == full[pid]
    assert eng._read_projection["shift_previews"] == full


def test_preview_keeps_signed_relief_owners_and_does_not_mutate_assignments():
    eng = relief_with_preassigned_rest()
    eng.P["new0"].pop("batchCheckedInFor")
    F.tick(eng, 433.99, advance_batches=True)
    F.push7_history(eng)  # Existing first-use history cache is not a live assignment.
    saved = deepcopy(eng.d)
    for pid, target in (("new1", "A0"), ("new3", "B0")):
        p = F.shift_previews(eng, 433.99, only_pid=pid)[pid]
        assert p["target"] == target
        assert p == F.shift_previews(eng, 433.99)[pid]
    assert eng.d == saved


def test_future_opening_rechecks_participating_posts_and_returns_same_route():
    eng = fixture((1,))
    eng.line("A")["posts"][0].update(open=False, opened=False, openAt="10:30", manual=False, occ=None)
    F.tick(eng, 600)
    member = eng.P["new0"]
    assert member["assign"]["notBefore"] == 630
    for at in (600, 629.999, 630):
        full = F.task_view(eng, member, at)
        assert full and "routeSignature" in full
        assert F.task_view(eng, member, at, route_only=True) == {k: full[k] for k in ("entryPost", "routes")}


@pytest.mark.parametrize("at", [420, 430, 433.99, 795, 805, 809.99])
def test_repeated_line_demands_match_uncached_shift_planning(monkeypatch, at):
    if at < 435:
        eng = relief_with_preassigned_rest()
        eng.P["new0"].pop("batchCheckedInFor", None)
    else:
        eng = fixture((3, 3, 2), now=at)
        for i in range(4):
            eng.P[f"new{i}"].update(state="notyet", start=810, readyAt=None, absences=[])
        eng.P["new3"]["initialPool"] = "rest"
        eng.P["new3"]["initialPoolRemaining"] = 8
        eng.line("A")["posts"][0].update(open=False, opened=False, openAt="13:39", occ=None)
        eng.P["B1"]["requestedExit"] = "out"
    F.push7_history(eng)
    original = deepcopy(eng.d)
    actual = F.shift_previews(eng, at)
    select = F.select_option

    def without_reuse(*args, **kwargs):
        kwargs["line_demands"] = None
        return select(*args, **kwargs)

    monkeypatch.setattr(F, "select_option", without_reuse)
    assert actual and actual == F.shift_previews(eng, at)
    assert eng.d == original


def test_tick_signature_tracks_opening_capture_early_draft_and_active_changes():
    state = {"status": "live", "initialDraft": {"x": 1}, "persons": {"1": {"state": "rest"}}}
    before = F._tick_signature(state, 419)
    state["initialDraft"]["x"] = 2
    assert F._tick_signature(state, 419) != before
    before = F._tick_signature(state, 420)
    state["dailyOpening"] = {"state": deepcopy(state)}
    assert F._tick_signature(state, 420) != before
    before = F._tick_signature(state, 420)
    state["persons"]["1"]["state"] = "onpost"
    assert F._tick_signature(state, 420) != before
