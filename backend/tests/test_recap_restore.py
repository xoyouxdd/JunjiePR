"""Daily Recap restoration must operate on a trusted final and reset both areas."""
from copy import deepcopy
from types import SimpleNamespace

import pytest
from fastapi import HTTPException
from app.routers import recap


@pytest.fixture
def draft(monkeypatch):
    user = SimpleNamespace(id=1, name="汇总人", has_role=lambda *args: True)
    who = recap.label(user)
    monkeypatch.setattr(recap, 'eligible', lambda db: [who])
    d = recap.blank("2026-12-13")
    d.update(duty=dict(FZC=who, ZTC=who), lead=who, rev=5,
             signed={slot: {"who": who} for slot in ("FZC", "ZTC")}, ok=dict(FZ=True, ZT=True))
    row = dict(id="a", k="event", s="HPS", area="FZ", state="已填写", v={"简述": "定稿"},
               origin=d["date"], who=who, by=who, ver=1)
    d["rows"]["a"] = row
    d["rows"]["b"] = dict(row, id="b")
    d["picks"] = ["b"]
    final = deepcopy({k:v for k,v in d.items() if k not in ("finals", "log")})
    d["finals"].append(dict(final, n=1))
    d.update(picks=[], rev=8, sent11=dict(rev=5))
    row.update(v={"简述":"修改"}, ver=2)
    d["rows"]["c"] = dict(row, id="c")
    state = dict(date=d["date"], days={d["date"]:d})

    def submit(op="restore", **extra):
        cmd = dict(day=d["date"], op=op, number=1, rev=8, final_rev=5)
        recap.change(state, {**cmd, **extra}, user, None)

    return d, submit


def test_restore_edits_additions_and_picks_atomically(draft):
    d, submit = draft
    saved = deepcopy(d["finals"])
    submit()
    assert d["finals"] == saved and d["rev"] == 9 and len(d["log"]) == 1
    assert set(d["rows"]) == {"a", "b"} and d["rows"]["a"]["v"] == {"简述":"定稿"}
    assert d["rows"]["a"]["ver"] == 3 and d["picks"] == ["b"]
    assert not d["ok"] and not d["signed"] and not d.get("sent11")
    with pytest.raises(HTTPException):
        submit("final")
    submit("sign", slots=[], groups=["FZ"])
    with pytest.raises(HTTPException):
        submit("final")
    submit("sign", slots=[], groups=["ZT"])
    submit("final")
    assert len(d["finals"]) == 2 and d["finals"][0] == saved[0]


@pytest.mark.parametrize("conflict", ["other", "handover", "linked", "pic", "pick", "follow", "roster", "pending",
                                      "day", "missing", "stale", "final", "previous"])
def test_conflict_does_not_remove_other_changes_or_sent_status(draft, conflict):
    d, submit = draft
    current = d["rows"]["c"]
    if conflict == "other":
        current["who"] = "同事"
    elif conflict == "handover":
        d["log"].append(dict(rev=6, who="同事", title="调整邮件交接项"))
    elif conflict == "linked":
        current["linked"] = True
    elif conflict == "pic":
        d["pics7"] = [dict(target="c")]
    elif conflict == "pick":
        d["picks"] = ["c"]
    elif conflict == "follow":
        current["num"] = "MOD-0001"
    elif conflict == "roster":
        d["duty"]["FZO"] = d["lead"]
    elif conflict == "pending":
        d["pending"] = {d["lead"]: ["待提交"]}
    elif conflict == "day":
        current["origin"] = "2026-12-12"
    elif conflict == "missing":
        del d["rows"]["a"]
    elif conflict == "stale":
        d["rev"] += 1
    elif conflict == "final":
        d["finals"][0]["rev"] += 1
    elif conflict == "previous":
        d["log"].append(dict(rev=6, who="同事", title="更新 HPS", after={"id":"c"}))
    before = deepcopy(d)
    with pytest.raises(HTTPException) as exc:
        submit()
    assert exc.value.status_code == 409 and before == d
