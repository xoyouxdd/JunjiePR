"""Run only on the local synthetic recap_fixture, after recap_ui."""
import sys, json, time, urllib.request, urllib.error, http.cookiejar
from concurrent.futures import ThreadPoolExecutor

base="http://127.0.0.1:"+str(int(sys.argv[1]))
def call(client,path,body=None,expected=200):
    req=urllib.request.Request(base+path,None if body is None else json.dumps(body).encode(),{"Content-Type":"application/json"})
    try:
        with client.open(req,timeout=12) as r:
            assert r.status==expected,(r.status,expected)
            return json.load(r)
    except urllib.error.HTTPError as e:
        assert e.code==expected,(e.code,e.read(),path)
def login(i):
    c=urllib.request.build_opener(urllib.request.HTTPCookieProcessor(http.cookiejar.CookieJar()))
    call(c,"/api/login",dict(employee_no=str(9738100+i),password="rotation-local-2026"))
    return c

assert call(urllib.request.build_opener(),"/health")["environment"]=="local"
sup,ta,gsm,am,om=map(login,[0,3,2,4,5])
path="/api/recap"
call(sup,path,expected=403)
call(login(6),path)
call(login(7),path,expected=403)
call(sup,path,{},403)
call(urllib.request.build_opener(),path,expected=401)
data=call(ta,path)
day=data["date"]
def send(client,op,status=200,**args):
    actor=call(client,path)["me"].split("·")[-1]
    return call(client,path,dict(actor=actor,day=day,op=op,epoch=data["epoch"],**args),status)
send(om,"sign",403,slots=["FZC"],groups=["FZ"])
send(ta,"roster",422,duty=data["days"][day]["duty"],lead=data["days"][day]["lead"])
call(sup,path,dict(op="roster",day=day,duty={},lead="",epoch=data["epoch"]),403)
send(gsm,"advance",403)
send(gsm,"next",403,name="")
send(ta,"roster",403,duty={"FZC": "无资格人员"},lead="")
send(gsm,"final",403)
def row(n):
    return dict(id="event-load",ver=n,value=dict(id="event-load",s="HPS",area="FZ",k="event",state="已填写",v={"时间":"12:34","简述":"虚构校验 "+str(n)}))
send(gsm,"rows",403,changes=[row(0)])
assert call(ta,path)["epoch"]==data["epoch"]
call(ta,"/__local/rotation-clock",dict(action="set",date="2026-11-07",time="01:00:00"))
board="/api/rotation-board/board"
for _ in range(15):
    before=call(ta,board)["day"]
    if before and before["persons"]:break
    time.sleep(.25)
assert before and before["persons"]
def read_board(i):
    start=time.perf_counter()
    d=call(ta,board)["day"]
    assert d["persons"]==before["persons"] and d["lines"]==before["lines"]
    return round((time.perf_counter()-start)*1000)
def writes():
    global data
    for n in range(12):
        data=send(ta,"rows",changes=[row(n)])
        if not n:
            send(ta,"rows",409,changes=[row(0)])
def poll(i):
    return call(gsm,path+"?since="+str(data["epoch"]))["epoch"]
with ThreadPoolExecutor(6) as pool:
    a=list(pool.map(read_board,range(12)))
    job=pool.submit(writes)
    jobs=[pool.submit(poll,i) for i in range(32)]
    b=list(pool.map(read_board,range(12)))
    job.result()
    for j in jobs:j.result()
assert call(ta,path)["days"][day]["rows"]["event-load"]["ver"]==12
print("PASS permissions, conflict, 12 writes / 32 polls, unchanged rotation persons + lines. Board ms baseline",a,"mixed",b)
