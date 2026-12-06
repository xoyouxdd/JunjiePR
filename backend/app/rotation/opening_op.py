"""Daily opening duties, shared by the roster, supervisor and live board."""
from hashlib import sha256

STARTS = {300, 315}


def change_shift(p, start, end):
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
        for pid, duty in previous.items():
            if duty and not people[pid].get('opCompleted'):
                people[pid]['opDuty'] = duty
        return
    order = sorted(members, key=lambda pid: sha256(f"{state['date']}:{pid}".encode()).digest())
    duties = {}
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
            selected = next((pid for pid in order if pid in trainers), None)
        if selected:
            duties[selected] = 'TR'
    elif designated is not None:
        raise ActionError('仅 8 人早班需要指定 TR')
    numbers = [f'OP{i}' for i in range(1, 8)]
    for pid in order:
        saved = previous.get(pid)
        if pid not in duties and saved in numbers:
            duties[pid] = saved
            numbers.remove(saved)
    for pid in order:
        if pid not in duties:
            duties[pid] = numbers.pop(0) if numbers else ''
    state['openingOp'] = duties
    for pid in previous.keys() - duties.keys():
        if pid in people:
            people[pid].pop('opDuty', None)
            people[pid].pop('opCompleted', None)
    for pid, duty in duties.items():
        p = people[pid]
        if not p.get('opCompleted'):
            if duty:
                p['opDuty'] = duty
            else:
                p.pop('opDuty', None)


def candidates(state):
    duties = state.get('openingOp', {})
    if len(duties) != 8 or 'TR' in duties.values():
        return []
    return [pid for pid in duties
            if not state['persons'][pid].get('opCompleted')
            and state['persons'][pid].get('state') in (None, 'notyet', 'op', 'pending')]
