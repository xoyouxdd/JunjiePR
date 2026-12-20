"""Shared checks for prestart management and screen views."""
from copy import deepcopy


def expected_manager_lines(display_lines, plan):
    """Check every displayed field plus the manager-only seat type derived from the saved plan."""
    expected = deepcopy(display_lines)
    for line in expected:
        for index, post in enumerate(line['posts']):
            assert 'planKind' not in post and 'plannedHoldReason' not in post
            slot = f"{line['id']}#{index}"
            for kind in ('seven', 'crew'):
                if plan[kind].get(slot):
                    assert post['occ'] == plan[kind][slot]
                    post['planKind'] = kind
    return expected
