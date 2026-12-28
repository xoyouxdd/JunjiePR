"""Inventory corrections use the selected original line, even for direct use without a bin."""
import pytest

from test_warehouse_trial import (trial, post, get, picture, versions, item_stock, add_item, outbound,
                                  line, PREFIX)


@pytest.mark.parametrize("disable,restore", [("archive","restore-global"), ("pause","restore-local")])
def test_correct_after_reactivation(trial, disable, restore):
    clients, _, _, _ = trial
    owner, picker = clients['owner'], clients['picker']
    item = add_item(owner, '合成物资档案', 3)
    tx = post(picker, '/transactions', outbound(picker, 'audit-take-all', [line(item, 1, 3)], [1]))
    assert item_stock(owner, item)['total'] == 0
    post(owner, f'/items/{item}/{disable}', dict(employee_no='SUPTEST01'))
    path = f"/transactions/{tx['id']}/correct"
    request = dict(item_id=item, position_id=1, version=versions(owner, 1)[1], quantity=2, reason='出库实发两箱')
    assert owner.post(PREFIX + path, json=request).status_code == 409
    after = item_stock(owner, item)
    assert not after['active'] and after['total'] == 0
    post(owner, f'/items/{item}/{restore}', {})
    request.update(version=versions(owner, 1)[1])
    post(owner, path, request)
    assert owner.post(PREFIX + path, json=request).status_code == 409
    for client in (picker, owner):
        assert item_stock(client, item)['total'] == 1
    network = get(owner, '/bootstrap?network=true')['sites'][0]
    assert next(row for row in network['items'] if row['id'] == item)['total'] == 1


def test_direct_stale(trial):
    clients, _, _, _ = trial
    a, b = clients['owner'], clients['peer']
    item = add_item(a, '直用核对样例')
    key = 'direct-audit-1'
    tx = post(a, '/transactions', dict(
        client_id=key, kind='inbound', lines=[line(item, 1, 7)],
        receipts=[dict(item_id=item, received=10, expected_unit='箱', direct_quantity=3, direct_destination='现场')],
        photos=[dict(item_id=item, photo_id=picture(a, binding=f'inbound:{key}:{item}'))]))
    path = f"/transactions/{tx['id']}"

    def read(client):
        return next(m for m in get(client, path)['movements'] if m['kind'] == 'direct')

    def change(client, n, revision):
        return client.post(PREFIX+path+'/correct', json=dict(
            item_id=item, position_id=None, quantity=n, reason='实地核对', correction_version=revision))

    original = read(b)
    assert original['effective_quantity'] == original['original_quantity'] == 3
    assert change(a, 2, read(a)['correction_version']).status_code == 200
    for n in (4, 2):
        assert change(b, n, original['correction_version']).status_code == 409
    refreshed = read(b)
    assert refreshed['effective_quantity'] == 2 and refreshed['original_quantity'] == 3
    assert next(v for v in get(a, '/assessment')['items'] if v['item_id'] == item)['direct_today'] == 2
    assert change(b, 4, refreshed['correction_version']).status_code == 200
    assert read(b)['effective_quantity'] == 4 and item_stock(a, item)['total'] == 7
