"""Only specifically authored, current dispatch notes belong on a shared screen."""
from types import SimpleNamespace

from fastapi.testclient import TestClient

from test_rotation_formal import app, seed, formal_daytime_runtime, seed_today, login, ok, SessionLocal
from app.rotation import screen_messages as messages, service as S
from app.rotation.forecast_service import manual_away


def test_only_authorized_handwritten_notes_during_the_original_hour(monkeypatch):
    cfg = SimpleNamespace(settings_json='{}')
    now = 1800000000
    monkeypatch.setattr(messages, 'time', lambda: now)
    actor = SimpleNamespace(name='培训师甲', can_broadcast=True)
    entry = {'pid':'1', 'name':'小林', 'state':'away', 'note':'班表备注', 'exception':{'reason':'个人情况'}}
    state = {'status':'live', 'ruleVersion':2, 'lines':[], 'persons':{'1':entry}}
    def items(at=now):
        return messages.display(cfg, state, at)['items']

    for value in (None, '', '   \n ', '出圈'):
        entry['away'] = manual_away({'reason':value, 'postedAt':now}, actor)
        assert not items()
    entry['away'] = manual_away({'reason':'不应上屏'}, SimpleNamespace(name='其他身份'))
    assert not items()
    entry['away'] = {'reason':'班表自动出圈', 'manual':{'actorName':'旧记录', 'reason':'没有发布时间'}}
    assert not items()
    entry.update(state='notyet', initialPool='away', initialAway=manual_away({'reason':'支援入口'},actor))
    assert items()[0]['label'] == '预排出圈'
    entry.update(state='away', away=entry.pop('initialAway'))
    assert not items(now-1)
    assert items(now+3599)[0]['text'] == '支援入口'
    assert not items(now+3600)
    cfg.settings_json = '{"screenTicker":{"minutes":2,"seconds":45}}'
    assert items(now+119)[0]['expiresAt'] == now+120
    assert not items(now+120)
    entry.update(state='rest')
    assert not items()
    entry.update(state='away')
    state['status'] = 'ended'
    assert not items()


def test_formal_playback_permissions_and_hold_remarks():
    aid = seed_today(rule_version=2)
    base = '/api/rotation-board'
    url = base+'/screen-ticker'
    playback = {'minutes':15, 'seconds':45}
    with TestClient(app) as lead, TestClient(app) as tr, TestClient(app) as display:
        login(lead, '9710020')
        login(tr, '9710010')
        ok(display.post('/api/login', json={'employee_no':'6666666','password':'1243'}))
        def feed():
            return ok(display.get('/api/rotation-screen/state'))['screenTicker']

        assert feed() == {'seconds':30,'items':[]}
        assert tr.put(url, json=playback).status_code == 403
        assert display.put(url, json=playback).status_code in (401,403)
        for key, value in [('minutes',0),('minutes',61),('minutes',True),('seconds',4),('seconds',301),('text','伪造')]:
            assert lead.put(url, json={**playback,key:value}).status_code == 422
        assert ok(lead.get(base+'/config'))['screenTicker'] == {'minutes':60,'seconds':30}
        rt = S.runtime_for(formal=True)
        version, draft = rt.version, rt.draft_version
        assert ok(lead.put(url, json=playback)) == playback
        assert rt.version > version and rt.draft_version == draft
        assert feed() == {'seconds':45,'items':[]}
        ok(lead.put(base+'/config', json={'settings':{'breakMin':17,'screenTicker':{'minutes':99}}}))
        assert ok(lead.get(base+'/config'))['screenTicker'] == playback
        with SessionLocal() as db:
            assert messages.playback(S.load_config(db,aid,read_only=True))['seconds'] == 30
        post = {'action':'post_hold', 'line':'A1', 'i':0, 'pid':'9710020'}
        for reason in ('', '现场持续定岗','  塔台交接  '):
            ok(tr.post(base+'/act', json={**post,'on':True,'reason':reason}))
            if reason.strip() == '塔台交接':
                [item] = feed()['items']
                assert item['label'] == '持续定岗' and item['text'] == '塔台交接'
                assert item['expiresAt'] - item['postedAt'] == 15*60
                with TestClient(app) as manager:
                    login(manager,'9710040')
                    ok(manager.put(url, json={'minutes':5, 'seconds':20}))
                assert feed()['items'][0]['expiresAt'] == item['postedAt']+300
            else:
                assert not feed()['items']
            ok(tr.post(base+'/act', json={**post,'on':False}))
            assert not feed()['items']
