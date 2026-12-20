"""Deterministic busy shift for UI checks using the regular engine and historical store."""
from app.rotation import daily, engine, forecast, observations, service as S
from test_rotation_forecast import fixture


def make_layout(db, aid, date):
    lines = [line for line in engine.DEFAULT_LINES if not line.get('standby')]
    eng = fixture(tuple(len(line['posts']) for line in lines), now=900)
    eng.h = S.DbHooks(db, aid, date)
    eng.d.update(date=date, lastTick=900, dailyOpening={'minute':540})
    names = ('林晓 叶宁 方可 陈嘉 周妍 韩清 孙越 罗文 许清 刘思远 李安 郭莉 余佳 郑言 谢林 '
             '胡晓 张宁 赵晓晴 程星 唐芸 蒋昕 冯辰 吴心悦 杜若 江舟 沈月 高遥 徐璐 朱熙 季雨 '
             '陆凡 陈琪 林佳音 袁涛 马明 齐林 季川 贺兰 夏言 安可 纪明 苏禾 顾晨').split()
    ids = {old: str(9840000+i) for i,old in enumerate(eng.P)}
    people = {}
    for i,(old,p) in enumerate(eng.P.items()):
        p.update(name=names[i], pid=ids[old], start=540, end=1080, ate=True)
        if old.startswith('new'):
            ready = [910, 916, 920, 935][int(old[-1])]
            p.update(readyAt=ready, breakStart=ready-15, arriveAnchor=ready-15)
        people[ids[old]]=p
    eng.d['persons']=people
    for i,(line,spec) in enumerate(zip(eng.d['lines'],lines)):
        lid=spec['id']
        line.update(id=lid, group=spec['group'], sortAt=851 if lid=='D1' else 855+i)
        for j,(post,slot) in enumerate(zip(line['posts'],spec['posts'])):
            post.update(occ=ids[post['occ']], key=f'{lid}-{j}', name=slot['name'], since=850+i)
            eng.P[post['occ']].update(line=lid, visited=[lid], lineStart=850+i, continuousStart=820+i)

    return eng,ids


def record_shift(db, aid, date):
    eng,ids=make_layout(db,aid,date)

    def observe(at):
        eng.d['lastTick']=at
        daily.capture_snapshot(db,aid,eng.d,eng.S,at)
        observations.sample_capacity(db,aid,eng,at)

    def step(at, fn=None):
        eng.h.now=at
        forecast.tick(eng,at)
        if fn: fn()
        observe(at)

    def enter(pid,at):
        assignment,_=forecast.confirmation_plan(eng,pid,at)
        assert forecast.execute(eng,pid,at,eng.P[pid]['name'],assignment['line'])['executed']

    def rest(pid,at):
        forecast.pool(eng,pid,'rest',at,eng.P[pid]['name'],confirmed=True)

    step(900)
    step(905)
    step(910,lambda:enter(ids['new0'],910))
    step(913,lambda:rest(ids['G4'],913))
    step(915)
    step(916,lambda:enter(ids['new1'],916))
    step(919,lambda:rest(ids['A4'],919))
    step(920)
    step(921)
    assert eng.P[ids['new2']]['state']=='exception'
    step(923,lambda:forecast.pool(eng,ids['G1'],'pending',923,'值班主管'))
    step(925,lambda:forecast.manual_place(eng,ids['new2'],'D1',2,'swap',925,'值班主管'))
    step(928,lambda:enter(ids['G4'],928))
    step(930)
    step(931,lambda:forecast.manual_place(eng,ids['new2'],'B1',1,'swap',931,'值班主管'))
    step(934,lambda:enter(ids['A4'],934))
    step(935,lambda:enter(ids['new3'],935))
