from .store import one
SCHEMA='''
CREATE TABLE IF NOT EXISTS consumers(id TEXT PRIMARY KEY,uid TEXT,service TEXT,status TEXT);
CREATE TABLE IF NOT EXISTS capability_claims(id TEXT PRIMARY KEY,consumer TEXT,version_id TEXT,generation INTEGER,at INTEGER,status TEXT);
CREATE TABLE IF NOT EXISTS migration_exemptions(id TEXT PRIMARY KEY,consumer TEXT,old_version TEXT,starts INTEGER,ends INTEGER,actor TEXT,status TEXT);
'''
def handle(db,x):
    op=x['op']
    if op=='register':
        old=one(db,'SELECT * FROM consumers WHERE id=?',(x['id'],))
        if old and old['uid']!=x['uid']:
            db.execute("UPDATE capability_claims SET status='stale' WHERE consumer=?",(x['id'],))
        db.execute('INSERT INTO consumers VALUES(?,?,?,?) ON CONFLICT(id) DO UPDATE SET uid=excluded.uid,service=excluded.service,status=excluded.status',(x['id'],x['uid'],x['service'],'active'))
        return {'decision':'consumer_registered'}
    if op=='claim':
        c=one(db,'SELECT * FROM consumers WHERE id=?',(x['consumer'],))
        v=one(db,'SELECT * FROM service_versions WHERE id=?',(x['version'],))
        prev=one(db,'SELECT MAX(generation) g FROM capability_claims WHERE consumer=?',(x['consumer'],))
        if not c or not v or c['uid']!=x['uid'] or c['service']!=v['service'] or (prev['g'] is not None and x['generation']<=prev['g']):return {'decision':'claim_denied'}
        db.execute('INSERT INTO capability_claims VALUES(?,?,?,?,?,?)',(x['id'],c['id'],v['id'],x['generation'],x['at'],'active'))
        return {'decision':'capability_claimed'}
    if op=='exempt':
        c=one(db,'SELECT * FROM consumers WHERE id=?',(x['consumer'],))
        if not c or x['uid']!=c['uid'] or x['ends']<=x['starts'] or not x['actor']:return {'decision':'exemption_denied'}
        db.execute('INSERT INTO migration_exemptions VALUES(?,?,?,?,?,?,?)',(x['id'],c['id'],x['old_version'],x['starts'],x['ends'],x['actor'],'active'))
        db.execute("UPDATE retire_plans SET status='review' WHERE old_version=? AND observed_through>=? AND observed_through<=? AND status IN ('ready','trial','completed')",(x['old_version'],x['starts'],x['ends']))
        return {'decision':'exemption_active'}
    return {'decision':'unknown_operation'}
