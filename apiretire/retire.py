from .store import one,rows
SCHEMA='''
CREATE TABLE IF NOT EXISTS usage_windows(id TEXT PRIMARY KEY,consumer TEXT,uid TEXT,version_id TEXT,at INTEGER,status TEXT);
CREATE TABLE IF NOT EXISTS retire_plans(id TEXT PRIMARY KEY,old_version TEXT,new_version TEXT,observed_through INTEGER,status TEXT);
CREATE TABLE IF NOT EXISTS cutover_receipts(id TEXT PRIMARY KEY,plan TEXT,at INTEGER,result TEXT,status TEXT);
'''
def blockers(db,old,new,through):
    users=rows(db,'SELECT * FROM consumers WHERE service=? AND status="active"',(old['service'],))
    blocked=[]
    for c in users:
        claim=one(db,"SELECT * FROM capability_claims WHERE consumer=? AND status='active' ORDER BY generation DESC LIMIT 1",(c['id'],))
        usage=one(db,'SELECT MAX(at) at FROM usage_windows WHERE consumer=? AND version_id=?',(c['id'],old['id']))
        exemption=one(db,"SELECT 1 FROM migration_exemptions WHERE consumer=? AND old_version=? AND status='active' AND starts<=? AND ends>=?",(c['id'],old['id'],through,through))
        if not claim or claim['version_id']!=new['id'] or claim['at']>through or exemption or (usage['at'] is not None and usage['at']>through-10):blocked.append(c['id'])
    return blocked

def handle(db,x):
    op=x['op']
    if op=='usage':
        c=one(db,'SELECT * FROM consumers WHERE id=?',(x['consumer'],))
        if not c or c['uid']!=x['uid']:return {'decision':'usage_denied'}
        db.execute('INSERT INTO usage_windows VALUES(?,?,?,?,?,?)',(x['id'],c['id'],c['uid'],x['version'],x['at'],'accepted'))
        db.execute("UPDATE retire_plans SET status='review' WHERE old_version=? AND status IN ('ready','trial','completed')",(x['version'],))
        return {'decision':'usage_observed'}
    if op=='plan':
        old=one(db,'SELECT * FROM service_versions WHERE id=?',(x['old_version'],))
        new=one(db,'SELECT * FROM service_versions WHERE id=?',(x['new_version'],))
        h=one(db,'SELECT * FROM health_receipts WHERE version_id=? ORDER BY at DESC LIMIT 1',(x['new_version'],))
        if not old or not new or old['service']!=new['service'] or new['replaces']!=old['id'] or new['status']!='active' or not h or h['status']!='healthy':return {'decision':'plan_denied'}
        blocked=blockers(db,old,new,x['through'])
        status='blocked' if blocked else 'ready'
        db.execute('INSERT INTO retire_plans VALUES(?,?,?,?,?)',(x['id'],old['id'],new['id'],x['through'],status))
        return {'decision':'retire_'+status,'blocked':blocked}
    if op=='cutover':
        p=one(db,'SELECT * FROM retire_plans WHERE id=?',(x['plan'],))
        h=one(db,'SELECT * FROM health_receipts WHERE version_id=? ORDER BY at DESC LIMIT 1',(p['new_version'],)) if p else None
        old=one(db,'SELECT * FROM service_versions WHERE id=?',(p['old_version'],)) if p else None
        new=one(db,'SELECT * FROM service_versions WHERE id=?',(p['new_version'],)) if p else None
        if not p or p['status'] not in ('ready','trial') or not h or h['status']!='healthy' or not old or not new or blockers(db,old,new,p['observed_through']):return {'decision':'cutover_denied'}
        status='completed' if x['result']=='success' else 'review'
        db.execute('INSERT INTO cutover_receipts VALUES(?,?,?,?,?)',(x['id'],p['id'],x['at'],x['result'],status))
        db.execute('UPDATE retire_plans SET status=? WHERE id=?',(status,p['id']))
        return {'decision':'cutover_'+status}
    return {'decision':'unknown_operation'}
