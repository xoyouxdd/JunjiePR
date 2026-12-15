"""Repeatable in-memory behavior/performance comparison; never starts a service.

Run from backend using its virtualenv. --source points at a saved rotation
package to interleave the pre-change baseline with the candidate. Timings cover
business calculation only, not database/network/browser notification latency.
"""
import argparse
from copy import deepcopy
import gc
import hashlib
import json
import random
from pathlib import Path
import statistics
import sys
from time import perf_counter_ns
from types import SimpleNamespace


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('--source', type=Path)
    parser.add_argument('--output', type=Path, required=True)
    parser.add_argument('--samples', type=int, default=50)
    parser.add_argument('--matrix-only', action='store_true')
    args = parser.parse_args()
    sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
    if args.source:
        import app.rotation
        app.rotation.__path__[:] = [str(args.source.resolve())]
    from app.rotation import forecast as F, mode101
    from app.rotation.post_transfer import transfer
    from app.rotation import engine as E

    shift_start = 810
    dispatch_at = F.batch_dispatch_at(shift_start) if hasattr(F, 'batch_dispatch_at') else 807

    class Records:
        def __init__(self):
            self.events, self.segments = [], []

        def log(self, *args):
            self.events.append(args)

        def segment(self, *args):
            self.segments.append(args)

        def week_minutes(self):
            return {}

    def fixture(counts=(3, 3), now=600):
        people = {}
        lines = []
        for n, count in enumerate(counts):
            lid = chr(65+n)
            posts = []
            for i in range(count):
                pid = lid + str(i)
                people[pid] = dict(pid=pid, name=pid, start=435, end=1200, state='onpost', role='rotation',
                                   flags=[], visited=[lid], line=lid, lineStart=435, continuousStart=420,
                                   ate=False, absences=[], assign=None, readyAt=None, breakKind=None)
                posts.append(dict(name=pid, occ=pid, key=pid, open=True, opened=True, manual=False, since=435))
            lines.append(dict(id=lid, group=lid, active=True, standby=False, posts=posts, sortAt=435))
        for i in range(4):
            pid = 'new' + str(i)
            people[pid] = dict(pid=pid, name=pid, start=435, end=1200, state='rest', role='rotation', flags=[],
                               visited=[], line=None, lineStart=None, continuousStart=None, ate=False,
                               absences=[], assign=None, readyAt=now, breakKind='rest', breakStart=now-15,
                               forecastOrder=str(i), arriveAnchor=now-15)
        day = dict(date='2026-11-05', status='live', ruleVersion=2, persons=people, lines=lines,
                   plan=dict(crew={}, seven={}, push7=[], lost=[]), confirmationEpoch='test', lastTick=now)
        eng = E.Engine(day, deepcopy(E.DEFAULT_SETTINGS), Records())
        F.initialize(eng)
        return eng

    def setup(count=4, special=False):
        eng = fixture((5, 5, 5, 5, 5, 5, 3, 4), now=807)
        eng.h = Records()
        sample = deepcopy(eng.P['new0'])
        for pid in list(eng.P):
            if pid.startswith('new'):
                del eng.P[pid]
        for i in range(count):
            pid = f'new{i}'
            eng.P[pid] = dict(deepcopy(sample), pid=pid, name=pid,
                             start=810, end=1335, state='notyet', readyAt=None,
                             breakKind=None, breakStart=None, arriveAnchor=None,
                             forecastOrder=f'{i:03}', batchCheckedInFor=810)
        if special:
            eng.line('A')['posts'][0]['name'] = '塔台'
            eng.line('B')['posts'][0]['name'] = '塔协'
            mode101.toggle(eng, True, dispatch_at - 1, 'test')
            eng.line('A')['posts'][0]['mode101']['target'] = None
            mode101.toggle(eng, False, dispatch_at, 'test')
            eng.P['C1']['requestedExit'] = 'sick'
            eng.P['D1']['end'] = 820
            eng.line('E')['posts'][-1].update(occ=None, openRequest=True)
            eng.P['E4'].update(state='other', line=None)
        return eng

    def batch(eng):
        booked = [p for p in eng.P.values() if p['pid'].startswith('new')]
        F.run_batch(eng, dispatch_at, shift_start, booked)
        F.plan(eng, dispatch_at)

    def ordinary(eng):
        p = eng.P['new0']
        p.update(state='rest', start=435, readyAt=807)
        F.plan(eng, 807)
        a = p['assign']
        F.execute_moves(eng, p, a, F.route(eng, a, 807), 807, 'test')

    def swap(eng):
        F.manual_place(eng, 'A0', 'B', 1, 'swap', 807, 'test')

    def move_post(eng):
        transfer(eng, {'line': 'A', 'target_line': 'G', 'post_key': 'A2', 'target_i': 1}, 807, 'test')

    scenarios = {
        'forecast': (lambda: setup(30), lambda e: F.plan(e, 807)),
        'ordinary': (setup, ordinary),
        'batch30': (lambda: setup(30), batch),
        'batch50': (lambda: setup(50), batch),
        'batch30_special': (lambda: setup(30, True), batch),
        'swap': (setup, swap),
        'post_transfer': (setup, move_post),
        'quiet_tick': (setup, lambda e: F.tick(e, 807)),
    }
    if args.matrix_only:
        digests = []
        for seed in range(160):
            rng = random.Random(seed)
            ids = iter(range(10000))
            F.uuid4 = lambda: SimpleNamespace(hex=f'bench{next(ids):08}')
            eng = setup(rng.choice((7, 15, 30, 50)))
            eng.S['lateShiftsByDay'] = {eng.d['date']: [810 * 60]}
            selected = rng.randint(2, 8)
            for line in eng.d['lines'][selected:]:
                for post in line['posts']:
                    del eng.P[post['occ']]
            eng.d['lines'] = eng.d['lines'][:selected]
            for line in eng.d['lines']:
                count = rng.randint(1, len(line['posts']))
                for post in line['posts'][count:]:
                    del eng.P[post['occ']]
                line['posts'] = line['posts'][:count]
                line['sortAt'] = rng.choice((435, 600, 605))
                for post in line['posts']:
                    p = eng.P[post['occ']]
                    p.update(end=rng.choice((820, 1200)), continuousStart=rng.choice((420, 600, None)))
                    if rng.random() < .12:
                        p['requestedExit'] = rng.choice(('sick', 'out'))
            if seed % 3:
                first = eng.d['lines'][0]['posts'][0]
                first['name'] = '塔台'
                mode101.toggle(eng, True, dispatch_at - 1, 'test')
                first['mode101']['target'] = rng.choice([None] + [p['key'] for p in eng.d['lines'][0]['posts']])
                if seed % 3 == 2:
                    mode101.toggle(eng, False, dispatch_at, 'test')
            if seed % 4 == 0:
                post = eng.d['lines'][-1]['posts'][-1]
                post['closeAt'] = '%02d:%02d' % divmod(dispatch_at, 60)
            F.tick(eng, dispatch_at, advance_batches=True)
            assert str(shift_start * 60) in eng.d.get('completedShiftBatches', {})
            for step in (1, 2, 3):
                elapsed_seconds = (shift_start - dispatch_at) * 20 * step
                minute, second = divmod(dispatch_at * 60 + elapsed_seconds, 60)
                at = minute + second / 60 if second else minute
                pending = next((p for p in eng.P.values() if p['state'] == 'pending' and p['end'] > at), None)
                if pending:
                    F.pool(eng, pending['pid'], 'rest', at, 'test', remaining=0)
                    F.plan(eng, at)
                    if pending.get('assign'):
                        a = pending['assign']
                        F.execute_moves(eng, pending, a, F.route(eng, a, at), at, 'test')
                F.tick(eng, at)
            value = json.dumps({'state': eng.d, 'events': eng.h.events, 'segments': eng.h.segments},
                               sort_keys=True, ensure_ascii=False, separators=(',', ':'))
            digests.append(hashlib.sha256(value.encode()).hexdigest())
        args.output.parent.mkdir(parents=True, exist_ok=True)
        args.output.write_text(json.dumps(digests, indent=2), encoding='utf-8')
        print(f'{len(digests)} deterministic multi-step scenarios saved')
        return
    results = {}
    for name, (create, execute) in scenarios.items():
        samples = []
        expected = None
        for i in range(args.samples + 3):
            ids = iter(range(10000))
            F.uuid4 = lambda: SimpleNamespace(hex=f'bench{next(ids):08}')
            eng = create()
            gc.collect()
            start = perf_counter_ns()
            execute(eng)
            elapsed = (perf_counter_ns() - start) / 1e6
            # JSON object key order is irrelevant; route/event/segment order is not.
            value = json.dumps({'state': eng.d, 'events': eng.h.events, 'segments': eng.h.segments},
                               sort_keys=True, ensure_ascii=False, separators=(',', ':'))
            digest = hashlib.sha256(value.encode()).hexdigest()
            if expected is None:
                expected = digest
            assert digest == expected, (name, 'nondeterministic outcome')
            if i >= 3:
                samples.append(elapsed)
        ordered = sorted(samples)
        results[name] = {'samples': samples, 'p50_ms': statistics.median(samples),
                         'p95_ms': ordered[max(0, int(len(ordered) * .95 + .999) - 1)],
                         'max_ms': max(samples), 'behavior_sha256': expected}
    args.output.parent.mkdir(parents=True, exist_ok=True)
    args.output.write_text(json.dumps(results, indent=2), encoding='utf-8')
    print(json.dumps({name: {k: v for k, v in value.items() if k != 'samples'}
                      for name, value in results.items()}, indent=2))


if __name__ == '__main__':
    main()
