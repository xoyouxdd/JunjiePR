"""Live arrangement fingerprint and hooks for an adjustment preview."""
import hashlib
import json

def fingerprint(state):
    value={'date':state['date'],'epoch':state.get('confirmationEpoch'),'closed':state.get('closed'),
           'lines':state['lines'],'plan':state.get('plan'),'persons':{pid:{k:p.get(k) for k in ('state','line','readyAt','assign','start','end','continuousStart','confirmationSequence','plannedOther','initialPool','initialPoolRemaining','manualPaused')} for pid,p in state['persons'].items()},
           'tasks':{key:(task['revision'],task['status']) for key,task in state.get('rotationTasks',{}).items()}}
    if 'postTransferRevision' in state:
        value['postTransferRevision'] = state['postTransferRevision']
    # A cancellation changes the manual route even when nobody is eligible
    # for an automatic assignment. Returning seats outlive the 101 switch.
    for line in state['lines']:
        for post in line['posts']:
            pid = post.get('occ')
            if post.get('mode101') and pid in value['persons']:
                person = state['persons'][pid]
                manual = (person.get('requestedAway') or {}).get('manual')
                if manual:
                    value['persons'][pid]['awayRequest'] = manual.get('requestId') or 'legacy'
                if person.get('requestedExit') == 'sick':
                    value['persons'][pid]['sickRequest'] = person.get('requestedSickId') or 'legacy'
    return hashlib.sha256(json.dumps(value,sort_keys=True,ensure_ascii=False).encode()).hexdigest()

class Hooks:
    def __init__(self,week): self.week=week;self.events=[]
    def log(self,*args): self.events.append(args)
    def segment(self,*args): pass
    def week_minutes(self): return self.week
