import json,tempfile,unittest
from pathlib import Path
import apiretire
from apiretire.store import connect,run,replay,one,rows

ROOT=Path(__file__).resolve().parents[1]
class SourceTests(unittest.TestCase):
    def setUp(self):
        self.tmp=tempfile.TemporaryDirectory();self.path=Path(self.tmp.name)/'db.sqlite';self.db=connect(str(self.path))
    def tearDown(self):self.db.close();self.tmp.cleanup()
    def apply(self,command,kind):
        values=json.loads((ROOT/'fixtures'/f'{command}_{kind}.json').read_text(encoding='utf-8'))
        return [run(self.db,command,x) for x in values]
    def normal(self):
        for command in ['service', 'consumer', 'retire']:self.apply(command,'normal')
    def test_six_fixtures_change_business_outcomes(self):
        actual=[]
        for command in ['service', 'consumer', 'retire']:actual += [x['decision'] for x in self.apply(command,'normal')]
        for command in ['service', 'consumer', 'retire']:actual += [x['decision'] for x in self.apply(command,'failure')]
        self.assertEqual(actual,['version_drafted', 'version_drafted', 'health_recorded', 'service_published', 'consumer_registered', 'capability_claimed', 'usage_observed', 'retire_ready', 'cutover_completed', 'health_recorded', 'exemption_active', 'usage_observed', 'cutover_denied'])
        report=replay(str(self.path));self.assertTrue(report['verified'],report['divergences'])
    def test_demo_path_replay_and_identity_conflict(self):
        path=json.loads((ROOT/'fixtures'/'path.json').read_text(encoding='utf-8'))
        for item in path:run(self.db,item['command'],item['input'])
        self.assertEqual(replay(str(self.path))['decisions'],len(path))
        first=path[0];self.assertEqual(run(self.db,first['command'],first['input'])['decision'],'version_drafted')
        self.assertEqual(run(self.db,first['command'],dict(first['input'],op='unknown'))['decision'],'event_identity_conflict')
    def test_module_is_local(self):
        print('module_file',apiretire.__file__)
        self.assertEqual(Path(apiretire.__file__).resolve().parents[1],ROOT)

    def test_late_old_usage_reopens_completed_cutover(self):
        self.normal();self.apply('retire','failure')
        self.assertEqual(one(self.db,"SELECT status FROM retire_plans WHERE id='p1'")['status'],'review')
    def test_recreated_consumer_loses_claim(self):
        self.normal();self.assertEqual(run(self.db,'consumer',{'event_id':'recreate','op':'register','id':'c1','uid':'uid2','service':'metrics'})['decision'],'consumer_registered')
        self.assertEqual(one(self.db,"SELECT status FROM capability_claims WHERE id='cl1'")['status'],'stale')
    def test_recovery_requires_new_health_and_observation_window(self):
        self.normal();self.apply('service','failure');self.apply('retire','failure')
        self.assertEqual(run(self.db,'retire',{'event_id':'bad-plan','op':'plan','id':'bad-plan','old_version':'v1','new_version':'v2','through':60})['decision'],'plan_denied')
        run(self.db,'service',{'event_id':'heal','op':'health','id':'heal','version':'v2','at':61,'status':'healthy'})
        self.assertEqual(run(self.db,'service',{'event_id':'republish','op':'publish','id':'republish','version':'v2','starts':62,'ends':120})['decision'],'service_published')
        self.assertEqual(run(self.db,'retire',{'event_id':'new-plan','op':'plan','id':'new-plan','old_version':'v1','new_version':'v2','through':65})['decision'],'retire_ready')
    def test_late_capability_and_new_exemption_cannot_cut_over(self):
        self.apply('service','normal');self.apply('consumer','normal')
        run(self.db,'consumer',{'event_id':'c2','op':'register','id':'c2','uid':'uid2','service':'metrics'})
        run(self.db,'consumer',{'event_id':'late-claim','op':'claim','id':'late-claim','consumer':'c2','uid':'uid2','version':'v2','generation':1,'at':40})
        self.assertEqual(run(self.db,'retire',{'event_id':'late-plan','op':'plan','id':'late-plan','old_version':'v1','new_version':'v2','through':30})['decision'],'retire_blocked')
        self.assertEqual(run(self.db,'retire',{'event_id':'too-early-cut','op':'cutover','id':'too-early-cut','plan':'late-plan','at':32,'result':'success'})['decision'],'cutover_denied')
    def test_exemption_after_ready_plan_reopens_it(self):
        self.normal()
        run(self.db,'consumer',{'event_id':'late-exempt','op':'exempt','id':'late-exempt','consumer':'c1','uid':'uid1','old_version':'v1','starts':25,'ends':35,'actor':'admin'})
        self.assertEqual(one(self.db,"SELECT status FROM retire_plans WHERE id='p1'")['status'],'review')
        self.assertEqual(run(self.db,'retire',{'event_id':'unsafe-cut','op':'cutover','id':'unsafe-cut','plan':'p1','at':32,'result':'success'})['decision'],'cutover_denied')
    def test_late_usage_inside_observation_window_reopens_plan(self):
        self.normal()
        run(self.db,'retire',{'event_id':'backfill-use','op':'usage','id':'backfill-use','consumer':'c1','uid':'uid1','version':'v1','at':25})
        self.assertEqual(one(self.db,"SELECT status FROM retire_plans WHERE id='p1'")['status'],'review')

