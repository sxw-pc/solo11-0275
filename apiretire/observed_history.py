"""Replay old writes and actual customer reads at persisted commit cuts."""
from .legacy_changes import STREAMS, UPDATES, apply
from .store import rows, tx

SCHEMA = '''
CREATE TABLE IF NOT EXISTS old_key(name TEXT PRIMARY KEY, value INTEGER NOT NULL);
CREATE TABLE IF NOT EXISTS old_commits(id INTEGER PRIMARY KEY, event TEXT UNIQUE);
CREATE TABLE IF NOT EXISTS customer_read(name TEXT PRIMARY KEY, position INTEGER NOT NULL, reply INTEGER NOT NULL);
'''
READS = {'U':({'x':1,'y':1},'z'), 'V':({'z':1,'y':1},'x')}


class ReadMismatch(Exception):
    pass


def replay(db, order, cuts, permit, updates=UPDATES):
    if len(order) != 6 or set(order) != set(UPDATES) or any(order.index(a)>order.index(b) for a,b in STREAMS):
        return {'decision':'invalid_writer_order'}
    if set(cuts) != set(READS) or not all(0 <= cut <= len(order) for cut in cuts.values()):
        return {'decision':'invalid_cuts'}
    if permit == 'cohort' and cuts['U'] != cuts['V']:
        return {'decision':'not_one_snapshot'}
    if permit == 'progress' and not cuts['U'] <= order.index('C') < order.index('B') < cuts['V']:
        return {'decision':'missing_progress_barrier'}
    db.executescript(SCHEMA)
    try:
        with tx(db):
            db.executemany('INSERT INTO old_key VALUES(?,0)', ((name,) for name in 'xyz'))
            for index in range(len(order)+1):
                for seat, (retained, request) in READS.items():
                    if cuts[seat] == index:
                        actual = {r['name']:r['value'] for r in rows(db,'SELECT * FROM old_key')}
                        if any(actual[k] != v for k,v in retained.items()):
                            raise ReadMismatch({'decision':'read_mismatch', 'seat':seat, 'actual':actual, 'cut':index})
                        db.execute('INSERT INTO customer_read VALUES(?,?,?)',(seat,index,actual[request]))
                if index < len(order):
                    apply(db, order[index], updates)
            return {'decision':'replayed','deliveries':rows(db,'SELECT * FROM customer_read ORDER BY name')}
    except ReadMismatch as failure:
        return failure.args[0]
