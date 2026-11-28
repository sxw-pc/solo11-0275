"""Legacy producer tapes and their atomic changes to a synthetic key-value unit."""

STREAMS = ('AC', 'BD', 'EF')
UPDATES = {'A':('x',1), 'C':('x',2), 'B':('z',1), 'D':('z',2),
           'E':('y',1), 'F':('y',2)}


def apply(db, event, updates):
    name, value = updates[event]
    db.execute('UPDATE old_key SET value=? WHERE name=?', (value, name))
    db.execute('INSERT INTO old_commits(event) VALUES(?)', (event,))
