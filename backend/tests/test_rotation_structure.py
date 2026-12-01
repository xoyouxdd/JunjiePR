"""Enforce migrated boundaries and exercise shared projection/application semantics."""
import ast
from copy import deepcopy
from pathlib import Path

import pytest

from app.rotation import forecast as F, mode101, transitions
from app.rotation.commands import configure_mode101
from test_rotation_forecast import fixture


@pytest.mark.parametrize('name', ['policies', 'routing', 'planning', 'transitions', 'mode101'])
def test_rule_modules_do_not_import_forecast_or_persistence(name):
    root = Path(__file__).resolve().parents[1] / 'app' / 'rotation'
    tree = ast.parse((root / f'{name}.py').read_text(encoding='utf-8'))
    for node in ast.walk(tree):
        if isinstance(node, ast.Import):
            for alias in node.names:
                assert not alias.name.startswith(('app.database', 'app.routers'))
                assert alias.name not in {'app.rotation.forecast', 'app.rotation.forecast_service', 'app.rotation.service'}
        if isinstance(node, ast.ImportFrom):
            assert not (node.module or '').startswith(('app.database', 'app.routers'))
            assert not (node.module == 'app.rotation' and any(
                alias.name in {'forecast', 'forecast_service', 'service'} for alias in node.names))
            assert node.module not in {'app.rotation.forecast', 'app.rotation.service'}
    if name == 'mode101':
        assert 'configure' not in {n.name for n in tree.body if isinstance(n, ast.FunctionDef)}


@pytest.mark.parametrize('function,owner', [
    ('sort_time', 'policies.py'), ('set_sort_time', 'policies.py'),
    ('sort_time_advances', 'policies.py'), ('route', 'routing.py'),
    ('demand', 'planning.py'), ('transfer_moves', 'transitions.py'),
    ('configure_mode101', 'commands.py'),
])
def test_migrated_operations_have_one_authoritative_implementation(function, owner):
    root = Path(__file__).resolve().parents[1] / 'app' / 'rotation'
    owners = []
    for path in root.glob('*.py'):
        tree = ast.parse(path.read_text(encoding='utf-8'))
        if any(isinstance(n, ast.FunctionDef) and n.name == function for n in tree.body):
            owners.append(path.name)
    assert owners == [owner]


def test_forecast_uses_explicit_shadow_without_replacing_engine_lines(monkeypatch):
    eng = fixture((3, 2))
    original = eng.d['lines']
    before = deepcopy(original)
    route = F.route

    def observe(*args, **kwargs):
        assert eng.d['lines'] is original
        assert kwargs['line'] is not eng.line(kwargs['line']['id'])
        return route(*args, **kwargs)

    monkeypatch.setattr(F, 'route', observe)
    F.plan(eng, 600)
    assert eng.d['lines'] is original and original == before


@pytest.mark.parametrize('returning', [False, True])
def test_projected_and_real_positions_and_clocks_use_same_change(returning):
    eng = fixture((4, 2))
    line = eng.line('A')
    if returning:
        line['posts'][0]['mode101'] = {'phase': 'return', 'target': None}
    assignment = {'owner': 'new0', 'line': 'A', 'kind': 'mode101_exit' if returning else 'push',
                  **({'target': 'A0'} if returning else {})}
    shadow = deepcopy(line)
    moves = F.route(eng, assignment, 600, line=shadow)
    starts = {pid: F.standing_since(p, float('inf')) for pid, p in eng.P.items()}
    transitions.project_change(transitions.prepare_change(shadow, assignment, moves, 600), starts)
    F.execute_moves(eng, eng.P['new0'], assignment, moves, 600, 'test')
    for key in ('sortAt', 'previousSortAt'):
        assert line.get(key) == shadow.get(key)
    for real, projected in zip(line['posts'], shadow['posts']):
        for key in ('occ', 'mode101', 'openRequest'):
            assert real.get(key) == projected.get(key)


def test_101_swap_never_temporarily_erases_fixed_markers(monkeypatch):
    eng = fixture((3, 2))
    tower = eng.line('A')['posts'][0]
    tower['name'] = '塔台'
    mode101.toggle(eng, True, 600, 'test')
    original = F.manual_place

    def observe(*args, **kwargs):
        assert mode101.fixed(tower)
        assert kwargs['allow_fixed'] == ('A0',)
        return original(*args, **kwargs)

    monkeypatch.setattr(F, 'manual_place', observe)
    configure_mode101(eng, {'action': 'mode101_swap', 'post_key': 'A0', 'pid': 'new0'}, 600, 'test')
    assert tower['occ'] == 'new0' and mode101.fixed(tower)
    assert eng.line('A')['sortAt'] == 435


def test_normal_manual_swap_cannot_use_101_command_exception():
    eng = fixture((3,))
    eng.line('A')['posts'][0]['name'] = '塔台'
    mode101.toggle(eng, True, 600, 'test')
    before = deepcopy(eng.d)
    with pytest.raises(F.ActionError):
        F.manual_place(eng, 'new0', 'A', 0, 'swap', 600, 'test')
    assert eng.d == before


def test_batch_does_not_run_full_disposable_forecast_for_each_person(monkeypatch):
    eng = fixture((3, 3))
    for p in eng.P.values():
        if p['pid'].startswith('new'):
            p.update(start=810, state='notyet', readyAt=None, batchCheckedInFor=810)

    def unexpected(*args, **kwargs):
        raise AssertionError('Batch must use shared selection against its own working state')

    monkeypatch.setattr(F, 'plan', unexpected)
    F.run_batch(eng, 807, 810, [p for p in eng.P.values() if p['pid'].startswith('new')])
    assert all(eng.P[f'new{i}']['state'] == 'onpost' for i in range(4))


def test_forecast_replaces_assignments_without_mutating_saved_task_objects():
    eng = fixture((3, 2))
    F.plan(eng, 600)
    assignments = {pid: p.get('assign') for pid, p in eng.P.items()}
    before = deepcopy(assignments)
    F.plan(eng, 601)
    assert assignments == before
    for pid, previous in assignments.items():
        if previous is not None:
            assert eng.P[pid]['assign'] is not previous


def test_0715_relief_batch_keeps_unrelated_forecast_until_normal_replan():
    eng = fixture((3, 2))
    eng.P['A0']['start'] = 420
    entrant = eng.P['new0']
    entrant.update(state='rest', start=435, breakStart=435, readyAt=450, batchCheckedInFor=435)
    unrelated = {'owner': 'new1', 'line': 'B', 'kind': 'push', 'target': None}
    eng.P['new1']['assign'] = deepcopy(unrelated)
    F.run_batch(eng, 432, 435, [entrant])
    assert eng.P['new0']['state'] == 'onpost'
    assert eng.P['new1']['assign'] == unrelated
