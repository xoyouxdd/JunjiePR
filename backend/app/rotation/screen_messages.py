"""Public dispatch notes for the rest-room display, independent of the shift clock."""
import json
from datetime import datetime
from time import time

from pydantic import BaseModel, ConfigDict, Field


SETTING = 'screenTicker'


class Playback(BaseModel):
    model_config = ConfigDict(extra='forbid', strict=True)
    minutes: int = Field(ge=1, le=60)
    seconds: int = Field(ge=5, le=300)


def playback(cfg):
    saved = json.loads(cfg.settings_json or '{}').get(SETTING, {})
    return {'minutes': saved.get('minutes', 60), 'seconds': saved.get('seconds', 30)}


def stamp(note, actor):
    # Only server-authorized, explicitly typed notes carry a timestamp. Moving
    # between pending, planned and active must never restart the one-hour limit.
    if (getattr(actor, 'can_broadcast', False)
            and note.get('reason', '').strip() not in ('', '现场持续定岗', '现场任务', '出圈')):
        note['postedAt'] = time()


def dispatch_notes(state):
    if not state or state.get('ruleVersion') != 2 or state.get('status') != 'live':
        return
    for p in state['persons'].values():
        if p['state'] == 'away':
            yield '已出圈', p, (p.get('away') or {}).get('manual')
        elif p['state'] == 'onpost' and p.get('requestedExit') == 'out' and not p.get('weeklyExitRequested'):
            yield '待接替出圈', p, (p.get('requestedAway') or {}).get('manual')
        elif p['state'] == 'notyet' and p.get('initialPool') == 'away':
            yield '预排出圈', p, (p.get('initialAway') or {}).get('manual')
    for line in state['lines']:
        for post in line['posts']:
            hold = post.get('hold') or post.get('draftHold')
            if not hold or hold.get('pid') not in state['persons']:
                continue
            person = state['persons'][hold['pid']]
            if post.get('hold') and post.get('occ') == person['pid'] and person['state'] == 'onpost':
                yield '持续定岗', person, hold
            elif post.get('draftHold') and person['state'] == 'notyet':
                yield '预予定岗', person, hold


def display(cfg, state, now):
    settings = playback(cfg)
    lifetime = min(60, settings['minutes']) * 60
    items = []
    for label, person, note in dispatch_notes(state):
        if not note or not note.get('postedAt') or not note.get('reason', '').strip():
            continue
        at = note['postedAt']
        if at <= now < at + lifetime:
            items.append({'label': label, 'name': person['name'], 'text': note['reason'],
                          'author': note.get('actorName') or note.get('by'), 'postedAt': at,
                          'time': datetime.fromtimestamp(at).strftime('%H:%M'), 'expiresAt': at + lifetime})
    items.sort(key=lambda item: item['postedAt'], reverse=True)
    return {'seconds': settings['seconds'], 'items': items}
