"""MOD Recap. The shared day has its own WAL and optimistic epoch."""
import json
import os
import re
import sqlite3
import uuid
from contextlib import closing
from copy import deepcopy
from datetime import date, datetime, timedelta
from pathlib import Path

from fastapi import APIRouter, Depends, HTTPException, Request, Response
from fastapi.responses import HTMLResponse

from app.database.connection import DATA_DIR, get_db
from app.runtime_environment import environment_kind
from app.services.identity import roles_at
from app.v2_auth import current_user
from app.v2_models import Employee, UserAccount

router = APIRouter()
ROLES = {"TA_GSM", "GSM", "AM", "OM"}
SLOTS = {a + s for a in ("FZ","ZT") for s in ("O","M","M1","M4","C")}
STORE = DATA_DIR / "mod-recap.sqlite3"


def enabled():
    env = environment_kind()
    if env == "production":
        return os.getenv("FZ_RECAP_ENABLED", "1") == "1"
    return env == "local" and os.getenv("FZ_RECAP_ENABLED") == "1"


def allowed(user):
    return enabled() and bool(user.role_codes & ROLES) and not getattr(user, "rotation_temporary", False)


def require(ok, message="没有此项操作权限", status=403):
    if not ok:
        raise HTTPException(status, message)


def access(request: Request, user=Depends(current_user)):
    require(request.cookies.get("rc_v2_session") and allowed(user))
    return user


def label(e):
    return re.sub(r'[^\w·.-]', '', e.name)[:32] + "·" + str(e.id)


def blank(day):
    return dict(date=day, duty={}, lead="", grants=[], rev=0, signed={}, picks=[], ok={}, rows={}, log=[], finals=[])


def connect():
    return sqlite3.connect(STORE, timeout=2)


def initialize():
    # Bootstrap before accepting requests. WAL mode persists across connections.
    with closing(connect()) as db:
        initialize_db(db)


def initialize_db(db):
    db.execute("PRAGMA journal_mode=WAL")
    db.execute("CREATE TABLE IF NOT EXISTS shared(id INTEGER PRIMARY KEY, epoch INTEGER, body TEXT)")
    if not db.execute("SELECT 1 FROM shared").fetchone():
        day = date.today().isoformat()
        state = dict(run=uuid.uuid4().hex,date=day,seq=0,days={day:blank(day)})
        db.execute("INSERT OR IGNORE INTO shared VALUES(1,0,?)",(json.dumps(state),))
        db.commit()


def eligible(db):
    staff = db.query(Employee).join(UserAccount, UserAccount.employee_id == Employee.id).filter(
        Employee.is_active.is_(True), UserAccount.enabled.is_(True)).all()
    roles = roles_at(db, [e.id for e in staff])
    return sorted(label(e) for e in staff if roles.get(e.id) and roles[e.id].code in ROLES)


@router.get("/recap")
def page(user=Depends(access)):
    text = (Path(__file__).parents[1] / "recap.html").read_text(encoding="utf8")
    return HTMLResponse(text.replace("__EMPLOYEE__", str(user.id)), headers={"Cache-Control":"no-store"})


@router.get("/api/recap")
def read(response: Response, since: int = -1, user=Depends(access), db=Depends(get_db)):
    response.headers["Cache-Control"] = "no-store"
    with closing(connect()) as con:
        epoch = con.execute("SELECT epoch FROM shared").fetchone()[0]
        if epoch != since:
            epoch, raw = con.execute("SELECT epoch,body FROM shared").fetchone()
    if epoch == since:
        return {"epoch":epoch,"me":label(user)}
    data = json.loads(raw)
    who = label(user)
    people = sorted(set(eligible(db)) | {who})
    return dict(data, epoch=epoch, me=who, people=people, qualified=people, viewers=people,
                managers=[who] if user.has_role("AM","OM") else [])


def handover(row):
    fields = ("时间","分类","简述","进度","负责人","下一步","预计确认","待确认结果")
    values = {k:v for k,v in row["v"].items() if k in fields}
    if not values.get("简述"):
        values["简述"] = next((row["v"][k] for k in ("跨景点信息","临时安排","次日交接")
                              if row["v"].get(k)), "持续事项")
    keys = ("id","k","s","area","by","who","time","created","origin","ver","state","num","assignDate")
    return dict({k:row[k] for k in keys if k in row}, v=values)


def change(state, cmd, user, db):
    who = label(user)
    manager = user.has_role("AM","OM")
    key = cmd["day"]
    d = state["days"][key]
    op = cmd["op"]
    now = datetime.now().isoformat(" ",timespec="seconds")
    duty = d["duty"]
    seats = {s for s,v in duty.items() if v == who}
    lead = seats and who == d["lead"]

    def log(title, before=None, after=None, **extra):
        d["rev"] += 1
        d["log"].insert(0,dict(rev=d["rev"],who=who,time=now,title=title,before=before,after=after,**extra))

    if op=="roster":
        require(allowed(user) and key == state["date"])
        new, boss = cmd["duty"], cmd["lead"]
        require(set(new) <= SLOTS and set(new.values()) <= set(eligible(db)) | {""})
        require(not boss or boss in new.values())
        for a in ("FZ","ZT"):
            require(not (new.get(a+"M") and (new.get(a+"M1") or new.get(a+"M4"))))
        require(boss != d["lead"] or any(new.get(slot,"") != duty.get(slot,"") for slot in SLOTS),
                "排班没有变化", 422)
        log("调整当值与汇总人",dict(duty,汇总=d["lead"]),dict(new,汇总=boss))
        d.pop("sent11",None)
        d.update(duty=new,lead=boss,signed={},ok={})
        return
    if op == "next":
        require(manager and key == state["date"] and (not cmd["name"] or (cmd["name"] in eligible(db) and any(cmd["name"] in r["v"].values() for r in d["rows"].values() if r["k"]=="next"))))
        d["nextLead12"]=cmd["name"]
        d["ok"].pop("FZ",None)
        d["signed"].pop("FZC",None)
        log("指定次日汇总 MOD")
        d.pop("sent11",None)
        return
    if op == "advance":
        require((manager or lead) and key == state["date"])
        tomorrow = (date.fromisoformat(key)+timedelta(days=1)).isoformat()
        require(tomorrow <= (date.today()+timedelta(days=1)).isoformat(),"不能连续提前切日",409)
        nxt = blank(tomorrow)
        for rid,r in d["rows"].items():
            if r.get("num") and r["v"].get("进度") not in (None,"已完成"):
                nxt["rows"][rid] = handover(r)
        nxt["previousPlan"] = [dict(site=r["s"],v=r["v"]) for r in d["rows"].values() if r["k"]=="next"]
        candidate = d.get("nextLead12") or d["rows"].get("next-FZ",{}).get("v",{}).get("Closing")
        if candidate and any(candidate in plan["v"].values() for plan in nxt["previousPlan"]):
            nxt["previousLead"] = candidate
        state["date"] = tomorrow
        state["days"][tomorrow] = nxt
        if d.get("sent11"):
            pending={token for owner,tokens in d.get("pending",{}).items() if owner in duty.values() for token in tokens}
            require(not pending.difference(d.get("deferred14",[])),"有新增草稿，请核对",409)
            del state["days"][key]
        return
    require(seats)
    if op == "draft":
        tokens = cmd["tokens"]
        require(len(tokens)<=32 and all(re.fullmatch("[a-f0-9-]{36}",t) for t in tokens))
        device = cmd["device"]
        require(re.fullmatch("[a-f0-9-]{36}",device))
        clients=d.setdefault("clients",{}).setdefault(who,{})
        if tokens:
            require(len(clients)<16 or device in clients)
            clients[device]=tokens
        else:
            clients.pop(device,None)
        d.setdefault("pending",{})[who]=sorted({token for group in clients.values() for token in group})
        return
    pending = {token for owner, tokens in d.get("pending",{}).items() if owner in duty.values() for token in tokens}
    if op == "defer":
        require(lead)
        tokens = set(cmd["tokens"]) & pending
        require(tokens)
        d["deferred14"]=list(tokens)
        d.setdefault("decisions14",[]).append(dict(who=who,time=now,count=len(tokens)))
        return
    if op in ("final", "restore") or (op=="receipt" and cmd["sent"]):
        require(not pending.difference(d.get("deferred14",[])),"有现场草稿待处理，请刷新核对",409)
    if op == "restore":
        require(lead and key == state["date"])
        require(set(filter(None, duty.values())) <= set(eligible(db)), "当值资格已变化，请调整排班", 409)
        restore_final(d, cmd, seats, who, log, now)
        return
    if op == "receipt":
        require(lead and d["finals"] and d["finals"][-1]["rev"] == d["rev"])
        if cmd["sent"]:
            d["sent11"] = dict(n=len(d["finals"]),rev=d["rev"],who=who,time=now)
            if key < state["date"]:
                del state["days"][key]
        else:
            d.pop("sent11",None)
        return
    d.pop("sent11",None)
    if op == "final":
        require(set(filter(None,duty.values())) <= set(eligible(db)),"当值资格已变化，请调整排班",409)
        require(lead and all(d["ok"].get(a) and duty.get(a+"C") for a in ("FZ","ZT")))
        require(all(not v or d["signed"].get(s,{}).get("who")==v for s,v in duty.items()))
        require(not d["finals"] or d["finals"][-1]["rev"] != d["rev"])
        n = len(d["finals"])+1
        log(f"定稿 V{n}",None,{"汇总人":who})
        d["finals"].append(dict({k:v for k,v in d.items() if k not in ("log","finals","grants","clients","pending","deferred14")},n=n,time=now,who=who))
    elif op == "sign":
        require(cmd["slots"] or cmd["groups"])
        require(len(set(cmd["slots"])) == len(cmd["slots"]) and len(set(cmd["groups"])) == len(cmd["groups"]))
        for slot in cmd["slots"]:
            require(slot in seats and slot not in d["signed"])
            d["signed"][slot] = dict(who=who,time=now)
            log(slot+" 本班确认",None,d["signed"][slot])
        for a in cmd["groups"]:
            require(a in ("FZ","ZT") and a+"C" in seats and a not in d["ok"])
            require(all(not v or s in d["signed"] for s,v in duty.items() if s.startswith(a) and s!=a+"C"))
            d["ok"][a] = d["signed"][a+"C"] = dict(who=who,time=now)
            log(a+" 收班确认",None,d["ok"][a])
    elif op == "picks":
        require(lead and set(cmd["ids"]) <= d["rows"].keys())
        log("调整邮件交接项",d["picks"],cmd["ids"])
        d["picks"]=cmd["ids"]
    elif op == "rows":
        apply_rows(state,d,cmd,seats,who,log,now,eligible(db))
    else:
        raise HTTPException(400,"不支持此操作")



def restore_final(d, cmd, seats, who, log, now):
    """Rebuild a working draft from the server's own final. Validate the entire diff first."""
    final = next((f for f in d["finals"] if f["n"] == cmd["number"]), None)
    require(final and final["rev"] == cmd["final_rev"] and d["rev"] == cmd["rev"],
            "定稿或工作稿已变化，请刷新后核对", 409)
    require(all(final.get(k) == d.get(k) for k in ("date", "duty", "lead", "nextLead12")),
            "排班发生变化，不可直接恢复", 409)
    later = [entry for entry in d["log"] if entry["rev"] > final["rev"] and entry["who"] != who]
    require(not any(e["title"] == "调整邮件交接项" or e.get("restoredFinal") for e in later),
            "交接选择已由他人修改，请逐项核对", 409)
    foreign = {v["id"] for e in later for v in (e.get("before"), e.get("after"))
               if isinstance(v, dict) and "id" in v}
    protected = {p.get("target") for data in (d, final) for p in data.get("pics7", [])}
    protected.update(d["picks"])
    changes, conflicts = [], []
    rows, saved = d["rows"], final["rows"]
    for rid in sorted(rows.keys() | saved.keys()):
        current, old = rows.get(rid), saved.get(rid)
        if current and old and current["state"] == old["state"] and current["v"] == old["v"]:
            continue
        row = current or old
        allowed = (current and current["who"] == who and rid not in foreign and rid not in protected
                   and any(s.startswith(row["area"]) for s in seats)
                   and (row["k"] != "audit" or row["s"] in seats)
                   and (not old or all(old[k] == current[k] for k in ("k", "s", "area"))))
        for value in (current, old):
            if value and (value["origin"] != d["date"] or value["k"] == "next"
                          or (value["k"] == "audit" or value["s"] == "General") and value["by"] != who
                          or value.get("num") or value.get("linked") or value.get("linkId")
                          or value["v"].get("进度") or value["v"].get("提醒截止")):
                allowed = False
        if not allowed:
            conflicts.append(row["s"] + " · " + rid)
        else:
            changes.append((rid, current, old))
    require(not conflicts, "以下记录涉及他人修改或受保护内容，请逐项核对：" + "、".join(conflicts), 409)
    require(changes or d["picks"] != final["picks"], "与当前内容一致", 409)
    require(set(final["picks"]) <= saved.keys(), "交接记录不完整，请逐项核对", 409)
    for rid, current, old in changes:
        if old:
            rows[rid] = dict(deepcopy(old), ver=current["ver"]+1, who=who, time=now)
        else:
            del rows[rid]
    before = d["picks"]
    d.update(picks=list(final["picks"]), stamps7=list(final.get("stamps7", [])), ok={})
    d.pop("sent11", None)
    for slot in list(d["signed"]):
        if slot in ("FZC", "ZTC") or (slot in seats and any(r["area"] == slot[:2] for _, r, _ in changes)):
            d["signed"].pop(slot)
    log(f"恢复定稿 V{final['n']} 为工作稿", before, d["picks"], restoredFinal=final["n"],
        restoredRows=[dict(id=rid, before=current, after=rows.get(rid)) for rid, current, _ in changes])


def apply_rows(state,d,cmd,seats,who,log,now,people):
    rows = d["rows"]
    require(0 < len(cmd["changes"]) <= 64)
    batch = d["rev"]+len(cmd["changes"])
    for item in cmd["changes"]:
        rid,r = item["id"],item["value"]
        require(re.fullmatch(r"[\w.·-]{1,150}",rid) and rid not in {"__proto__","constructor","prototype"})
        old = rows.get(rid)
        require(item["ver"] == (old or {}).get("ver",0),"记录已更新，请重新核对",409)
        row = r or old
        kind,site,a = row["k"],row["s"],row["area"]
        require(kind in ("audit","ops","general","event","va","sick","signal","down","next"))
        require(site in (SLOTS if kind=="audit" else {"FZ","ZT"} if kind=="next" else {"General"} if kind=="general" else {"SDMT","MAZE","WTP","HPS","热力追踪","General","LEAD"}))
        require(a in ("FZ","ZT") and any(s.startswith(a) for s in seats))
        if site!="General":
            require(a==("ZT" if site=="热力追踪" or site.startswith("ZT") else "FZ"))
        if kind=="audit":
            require(site in seats)
        if old:
            require(all(old[k]==row[k] for k in ("area","s","k")))
            if kind=="audit" or site=="General":
                require(old["by"]==who)
        if cmd.get("undo"):
            source = next(l for l in d["log"] if l.get("batch13")==cmd["undo"] and l["after"]["id"]==rid)
            require(old and old==source["after"] and source["who"]==who)
            require((source["before"] is None and r is None) or (source["before"] and r and r["v"]==source["before"]["v"]))
        if r is None:
            require(d["date"] == state["date"] or not old.get("num"),"已延续的跟进请在今日处理",409)
            require(cmd.get("undo") and old and old["who"]==who and (old["origin"]==d["date"] or old.get("num")) and rid not in d["picks"])
            require(not old.get("num") or old["v"].get("进度")=="待处理")
            require(not d["finals"] or rid not in d["finals"][-1]["rows"])
            del rows[rid]
        else:
            require(r["id"]==rid and r["state"] in ("已填写","无异常","待确认","未填写","未执行"))
            v=r["v"]
            require(all(isinstance(k,str) and re.fullmatch(r"[一-龥A-Za-z0-9 /_·（）()　-]{1,48}",k) and k not in ("__proto__","constructor","prototype") for k in v))
            require(isinstance(v,dict) and all(isinstance(t,str) and len(t)<=5000 for t in v.values()))
            require(not re.search(r'1[3-9]\d{9}|@|https?://',json.dumps(v,ensure_ascii=False)),"请移除敏感信息",422)
            if old and old["origin"]!=d["date"]:
                require(old.get("num") and all(v.get(k)==value for k,value in old["v"].items() if k not in {"进度","负责人","下一步","预计确认","待确认结果","关闭结果","确认人","确认时间"}))
            if kind=="next":
                require(set(v.values()) <= set(people)|{""})
            r={k:r[k] for k in ("id","area","s","k","state","v","assignDate","sources10","linked","linkId","source") if k in r}
            r.update(ver=item["ver"]+1,who=who,time=now,origin=d["date"],created=now,by=who)
            if old:
                for k in ("created","by","origin","num"):
                    if k in old:
                        r[k]=old[k]
                require(old["v"].get("进度")!="已完成")
            if v.get("进度") or r.get("num"):
                require(v.get("进度") in ("待处理","跟进中","待确认","已完成"))
                if not r.get("num"):
                    state["seq"]+=1
                    r["num"]="MOD-%04d"%state["seq"]
                if v["进度"]=="已完成":
                    require(old and old.get("num") and v.get("关闭结果","").strip(),"请填写关闭结果",422)
                    v.update(确认人=who,确认时间=now)
                if not old and item["value"].get("origin",d["date"]) < d["date"]:
                    r["origin"]=date.fromisoformat(item["value"]["origin"]).isoformat()
            rows[rid]=r
        log("更新 "+site,old,r,batch13=batch)
        d["ok"].pop(a,None)
        d["signed"].pop(a+"C",None)
        for s in seats:
            if s.startswith(a) and (kind!="audit" or s==site):
                d["signed"].pop(s,None)
        if d["date"]!=state["date"]:
            d["late15"]=dict(who=who,what=site,time=now)
            if r and r.get("num"):
                require(not old or not old.get("num"),"请在今天更新已延续事项",409)
                for date_key,current in state["days"].items():
                    if date_key <= d["date"]:
                        continue
                    require(rid not in current["rows"] and not current.get("sent11"),"后续运营日已有记录，请在今日核对",409)
                    current["rows"][rid]=handover(r)
                    current["rev"]+=1
                    current["ok"].pop(a,None)
                    current["signed"].pop(a+"C",None)
                    current["log"].insert(0,dict(rev=current["rev"],who=who,time=now,
                        title="原日补录 · 新增跟进",before=None,after=current["rows"][rid]))
    head=d["log"][0]
    for k in ("input14","base15","opts15","added13"):
        if k in cmd:
            head[k]=cmd[k]
    if cmd.get("undo"):
        prior=next(l for l in d["log"] if l["rev"]==cmd["undo"])
        require(prior["who"]==who and not prior.get("undone13"))
        require(all(not f["rev"]>=prior["rev"] for f in d["finals"]))
        require({e["after"]["id"] for e in d["log"] if e.get("batch13")==cmd["undo"]}=={i["id"] for i in cmd["changes"]})
        prior["undone13"]=True
        d["stamps7"]=[s for s in d.get("stamps7",[]) if s not in prior.get("added13",[])]
        head.pop("batch13",None)
    else:
        stamps=cmd.get("added13",[])
        require(not set(stamps).intersection(d.get("stamps7",[])),"该内容已提交",409)
        d.setdefault("stamps7",[]).extend(stamps)


@router.post("/api/recap")
def write(cmd: dict, user=Depends(access), db=Depends(get_db)):
    require(cmd.get("actor")==str(user.id))
    require(not re.search(r'1[3-9]\d{9}|@|https?://',str(cmd.get("input14",""))),"请移除敏感信息",422)
    require(len(json.dumps(cmd))<400000,"单次提交过大",413)
    with closing(connect()) as con:
        epoch,raw=con.execute("SELECT epoch,body FROM shared").fetchone()
        require(epoch==cmd.get("epoch"),"协作有更新",409)
        state=json.loads(raw)
        try:
            change(state,cmd,user,db)
        except (StopIteration,KeyError,TypeError,ValueError,AttributeError):
            raise HTTPException(422,"请核对记录格式")
        with con:
            updated=con.execute("UPDATE shared SET body=?,epoch=epoch+1 WHERE epoch=?",
                                (json.dumps(state,ensure_ascii=False),epoch))
            require(updated.rowcount,"协作有更新",409)
    return dict(state,epoch=epoch+1)
