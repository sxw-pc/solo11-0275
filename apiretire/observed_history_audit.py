"""Two true observed-history receipts and complete fixed-writer counterexamples."""
from itertools import product
import json

from .legacy_changes import UPDATES
from .observed_history import replay
from .store import connect


def run(order, u, v, permit, updates=UPDATES):
    db = connect(':memory:')
    try:
        return replay(db, order, {'U':u,'V':v}, permit, updates)
    finally:
        db.close()


def fixed_order(order, permit):
    tried = []
    for u, v in product(range(7), repeat=2):
        result = run(order, u, v, permit)
        if result['decision'] == 'replayed':
            tried.append([u, v])
    return tried


def audit():
    cohort = run('ABECDF', 3, 3, 'cohort')
    progress = run('AECBDF', 2, 4, 'progress')
    changed = run('ABECDF',3,3,'cohort',UPDATES | {'B':('z',3)})
    serial_cohort = fixed_order('ACBDEF','cohort')
    serial_progress = fixed_order('ACBDEF','progress')
    balanced_cohort = fixed_order('ABECDF','cohort')
    balanced_progress = fixed_order('ABECDF','progress')
    balanced_progress_real = run('ABECDF',3,4,'progress')
    closed_fast = run('AECBDF',4,4,'cohort')
    assert cohort == {'decision':'replayed','deliveries':[{'name':'U','position':3,'reply':1},
                                                         {'name':'V','position':3,'reply':1}]}
    assert progress == {'decision':'replayed','deliveries':[{'name':'U','position':2,'reply':0},
                                                           {'name':'V','position':4,'reply':2}]}
    assert changed == {'decision':'read_mismatch','seat':'V','actual':{'x':1,'y':1,'z':3},'cut':3}
    assert serial_cohort == serial_progress == balanced_progress == []
    assert balanced_cohort == [[3,3]] and balanced_progress_real == {'decision':'missing_progress_barrier'}
    assert closed_fast['decision'] == 'read_mismatch' and closed_fast['seat'] == 'U'
    return locals()


if __name__ == '__main__':
    print(json.dumps(audit(),indent=2,sort_keys=True))
