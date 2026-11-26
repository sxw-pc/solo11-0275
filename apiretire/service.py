from .store import one
SCHEMA='''
CREATE TABLE IF NOT EXISTS service_versions(id TEXT PRIMARY KEY,service TEXT,version INTEGER,replaces TEXT,status TEXT);
CREATE TABLE IF NOT EXISTS route_windows(id TEXT PRIMARY KEY,service TEXT,version_id TEXT,starts INTEGER,ends INTEGER,status TEXT);
CREATE TABLE IF NOT EXISTS health_receipts(id TEXT PRIMARY KEY,version_id TEXT,at INTEGER,status TEXT);
'''
def handle(db,x):
    op=x['op']
    if op=='version':
        old=one(db,'SELECT MAX(version) v FROM service_versions WHERE service=?',(x['service'],))
        if old['v'] is not None and x['version']<=old['v']:return {'decision':'version_denied'}
        if x.get('replaces') and not one(db,'SELECT 1 FROM service_versions WHERE id=? AND service=?',(x['replaces'],x['service'])):return {'decision':'missing_dependency'}
        db.execute('INSERT INTO service_versions VALUES(?,?,?,?,?)',(x['id'],x['service'],x['version'],x.get('replaces'), 'draft'))
        return {'decision':'version_drafted'}
    if op=='health':
        v=one(db,'SELECT * FROM service_versions WHERE id=?',(x['version'],))
        if not v:return {'decision':'health_denied'}
        db.execute('INSERT INTO health_receipts VALUES(?,?,?,?)',(x['id'],x['version'],x['at'],x['status']))
        if x['status']=='failed':
            db.execute("UPDATE service_versions SET status='unhealthy' WHERE id=?",(v['id'],))
            db.execute("UPDATE retire_plans SET status='review' WHERE new_version=? AND status IN ('ready','trial')",(v['id'],))
        return {'decision':'health_recorded'}
    if op=='publish':
        v=one(db,'SELECT * FROM service_versions WHERE id=?',(x['version'],))
        h=one(db,'SELECT * FROM health_receipts WHERE version_id=? ORDER BY at DESC LIMIT 1',(x['version'],))
        if not v or not h or h['status']!='healthy' or x['ends']<=x['starts'] or h['at']>x['starts']:return {'decision':'publish_denied'}
        db.execute('INSERT INTO route_windows VALUES(?,?,?,?,?,?)',(x['id'],v['service'],v['id'],x['starts'],x['ends'],'active'))
        db.execute("UPDATE service_versions SET status='active' WHERE id=?",(v['id'],))
        return {'decision':'service_published'}
    return {'decision':'unknown_operation'}
