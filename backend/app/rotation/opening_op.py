"""Daily opening duties, shared by the roster, supervisor and live board."""
from hashlib import sha256

STARTS = {300, 315}
NUMBERS = tuple(f'OP{i}' for i in range(1, 8))
DUTIES = (*NUMBERS, 'TR', '')


def seed(state, cells):
    saved = {pid: c['opDuty'] for pid, c in cells.items() if 'opDuty' in c}
    if saved:
        state['openingOp'] = saved
        state['openingCleared'] = [pid for pid in saved if cells[pid].get('opCleared')]


def active_tr(p):
    away = p.get('away') or {}
    return (p.get('state') == 'away' and p.get('opDuty') == 'TR'
            and away.get('fixed') and away.get('reason') == 'TR')


def editable(p):
    return active_tr(p) or (not p.get('opCompleted') and p.get('state') in (None, 'notyet', 'op', 'pending'))


def revision(state):
    """Refresh live duty controls independently of frozen opening snapshots."""
    duties = state.get('openingOp', {})
    if not duties:
        return ''
    rows = [(pid,duty,bool(editable(state['persons'][pid])),pid in state.get('openingCleared', []))
            for pid,duty in sorted(duties.items()) if pid in state['persons']]
    return sha256(repr(rows).encode()).hexdigest()


def adjust(db, state, pid, duty, *, syncing=False, manual_clear=True, restoring=False):
    from app.rotation.engine import ActionError
    duties = state['openingOp']
    people = state['persons']
    if duty not in DUTIES:
        raise ActionError('OP/TR 标记无效')
    if pid not in duties or not editable(people[pid]):
        if syncing:
            return
        raise ActionError('该人员不在可调整的早班中')
    old = duties[pid]
    other = next((k for k,v in duties.items() if duty and v == duty and k != pid), None)
    if other and not editable(people[other]):
        if syncing:
            return
        raise ActionError('该编号已完成或人员已离开早班')
    changes = {pid: duty}
    if other:
        changes[other] = old
    elif duty == 'TR' and old and not restoring:
        spare = next((k for k,v in duties.items() if not v and k not in state.get('openingCleared', [])
                      and editable(people[k])), None)
        if spare:
            changes[spare] = old
    for k,v in changes.items():
        if v == 'TR' and duties[k] != 'TR':
            if len(duties) != 8:
                if syncing:
                    return
                raise ActionError('仅 8 人早班需要指定 TR')
            trainers = trainer_ids(db, list(duties), state['date'])
            if trainers and k not in trainers:
                if syncing:
                    return
                raise ActionError('本班已有 TR，请选择具备当日 TR 身份的员工')
    cleared = set(state.get('openingCleared', []))
    for k,v in changes.items():
        if v or (k == pid and not manual_clear):
            cleared.discard(k)
        elif k == pid or pid in state.get('openingCleared', []):
            cleared.add(k)
    state['openingCleared'] = sorted(cleared)
    duties.update(changes)
    apply_labels(state)
    return True


def sync_duties(db, state, duties, *, restoring=False):
    def apply(pid):
        duty, manual_clear = duties[pid]
        return adjust(db, state, pid, duty, syncing=True,
                      manual_clear=manual_clear, restoring=restoring)

    skipped = [pid for pid in duties if not apply(pid)]
    if restoring and skipped and len(skipped) < len(duties):
        # A restored OP may initially be occupied by someone who cannot swap into TR.
        # Once their own number is restored, retry with the same eligibility checks.
        skipped = [pid for pid in skipped if not apply(pid)]
    return skipped


def release_tr(p):
    # Only the fixed absence created by TR can be reversed by a label edit.
    if active_tr(p):
        p.update(role='op', state='notyet', away=None)
        p.pop('opCompleted', None)
        p.pop('opDuty', None)
        p['confirmationSequence'] = p.get('confirmationSequence', 0) + 1


def apply_labels(state):
    for pid, duty in state['openingOp'].items():
        p = state['persons'][pid]
        if duty != 'TR' and p.get('opDuty') == 'TR':
            release_tr(p)
        if not p.get('opCompleted'):
            if duty:
                p['opDuty'] = duty
            else:
                p.pop('opDuty', None)


def change_shift(p, start, end):
    if start not in STARTS:
        release_tr(p)
    if p.get('role') in ('op', 'rotation') and not p.get('initialPool') and not p.get('opCompleted'):
        if p['start'] not in STARTS and start in STARTS:
            p['role'] = 'op'
        elif p['start'] in STARTS and start not in STARTS and p['role'] == 'op':
            p['role'] = 'rotation'
    p.update(start=start, end=end)


def trainer_ids(db, members, day):
    from app.v2_models import Employee
    from app.services.identity import base_roles_at
    employees = db.query(Employee.id, Employee.employee_no).filter(
        Employee.employee_no.in_(members), Employee.is_active.is_(True)).all()
    roles = base_roles_at(db, [e.id for e in employees], day)
    return {e.employee_no for e in employees if (role := roles.get(e.id)) and role.active and role.code == 'TR'}


def prepare(db, state, *, designated=None):
    """Keep occupied numbers on edits. Use a daily shuffle that older unsaved drafts can reproduce."""
    from app.rotation.engine import ActionError
    people = state['persons']
    previous = state.get('openingOp', {})
    initial = state.get('initialDraft', {}).get('persons', {}) if 'openingOp' not in state else {}
    members = []
    for pid, p in people.items():
        if p.get('start') not in STARTS or p.get('initialPool') or p.get('role') == 'excluded':
            continue
        if p.get('role') == 'op' or pid in previous and p.get('opCompleted'):
            members.append(pid)
        elif initial.get(pid, {}).get('role') == 'op' and p.get('state') not in ('notyet','op','pending'):
            members.append(pid)
            p['opCompleted'] = True
    same = set(members) == previous.keys()
    if same and designated is None and 'openingOp' in state:
        apply_labels(state)
        return
    cleared = set(state.get('openingCleared', [])) & set(members)
    if 'openingCleared' in state:
        state['openingCleared'] = sorted(cleared)
    order = sorted(members, key=lambda pid: sha256(f"{state['date']}:{pid}".encode()).digest())
    duties = dict.fromkeys(sorted(cleared), '')
    if len(order) == 8:
        selected = next((pid for pid in order if previous.get(pid) == 'TR'), None)
        trainers = trainer_ids(db, order, state['date']) if not selected else set()
        if designated is not None:
            if selected or designated not in candidates(state):
                raise ActionError('早班 TR 安排已变化，请刷新每日班表')
            if trainers and designated not in trainers:
                raise ActionError('本班已有 TR，请选择具备当日 TR 身份的员工')
            selected = designated
        elif selected is None:
            selected = next((pid for pid in order if pid in trainers and pid not in cleared
                             and editable(people[pid])), None)
        if selected:
            duties[selected] = 'TR'
            if selected in cleared:
                state['openingCleared'].remove(selected)
    elif designated is not None:
        raise ActionError('仅 8 人早班需要指定 TR')
    numbers = list(NUMBERS)
    for pid in order:
        saved = previous.get(pid)
        if pid not in duties and saved in numbers:
            duties[pid] = saved
            numbers.remove(saved)
    for pid in order:
        if pid not in duties:
            # A completed shift keeps its old number or empty slot, never a new assignment.
            duties[pid] = numbers.pop(0) if numbers and editable(people[pid]) else ''
    state['openingOp'] = duties
    for pid in previous.keys() - duties.keys():
        if pid in people:
            people[pid].pop('opDuty', None)
            people[pid].pop('opCompleted', None)
    apply_labels(state)


def candidates(state, *, db=None):
    duties = state.get('openingOp', {})
    if len(duties) != 8 or 'TR' in duties.values():
        return []
    trainers = trainer_ids(db, list(duties), state['date']) if db is not None else set()
    return [pid for pid in duties if editable(state['persons'][pid]) and (not trainers or pid in trainers)]
