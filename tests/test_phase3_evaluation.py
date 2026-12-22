import json, os, tempfile, unittest
from unittest.mock import patch
from mintora.db import init_db, get_db
from mintora.pipeline import monitor

class EvaluationFlywheelTests(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.path = os.path.join(self.tmp.name, 'evaluation.sqlite')
        init_db(self.path)
        self.db = get_db(self.path)
        self.db.execute("INSERT INTO offices(slug,name_ar,name_en,complexity,sort_order,created_at) VALUES('qa','جودة','QA','standard',1,'now')")
        self.db.execute("INSERT INTO tasks(id,title,description,office_id,status,created_at,updated_at) VALUES('t1','title','desc',1,'done','now','now')")
        self.db.commit()
        self.db.close()
    def tearDown(self): self.tmp.cleanup()

    @patch('mintora.pipeline.call')
    def test_monitor_rejects_below_min_score(self, mocked):
        mocked.return_value={'output':json.dumps({'score':79,'passed':True,'hallucination_detected':False,'critical_errors':[],'feedback':'below threshold','root_cause':'missing detail'}),'provider':'test','model':'test'}
        score, passed, *_ = monitor('candidate','title','desc','ctx',80)
        self.assertEqual(score,79); self.assertFalse(passed)

    @patch('mintora.pipeline.call')
    def test_monitor_rejects_hallucination_even_with_high_score(self, mocked):
        mocked.return_value={'output':json.dumps({'score':99,'passed':True,'hallucination_detected':True,'critical_errors':[],'feedback':'unsupported claim','root_cause':'fabrication'}),'provider':'test','model':'test'}
        score, passed, _, _, hallucination, _, _ = monitor('candidate','title','desc','ctx',85)
        self.assertEqual(score,99); self.assertFalse(passed); self.assertTrue(hallucination)

    @patch('mintora.pipeline.call')
    def test_monitor_rejects_critical_errors(self, mocked):
        mocked.return_value={'output':json.dumps({'score':96,'passed':True,'hallucination_detected':False,'critical_errors':['unsafe step'],'feedback':'unsafe','root_cause':'missing safety review'}),'provider':'test','model':'test'}
        _, passed, _, _, _, errors, _ = monitor('candidate','title','desc','ctx',85)
        self.assertFalse(passed); self.assertEqual(errors,['unsafe step'])

    def test_evaluation_and_lesson_schema(self):
        db=get_db(self.path)
        db.execute("INSERT INTO evaluation_events(task_id,event_type,score,min_score,reason,root_cause,created_at) VALUES('t1','qa_reject',60,85,'reason','cause','now')")
        db.execute("INSERT INTO institutional_lessons(task_id,source_event,category,lesson,prevention,created_at) VALUES('t1','qa_reject','accuracy','verify claims','require evidence','now')")
        self.assertEqual(db.execute('SELECT COUNT(*) FROM evaluation_events').fetchone()[0],1)
        self.assertEqual(db.execute('SELECT COUNT(*) FROM institutional_lessons').fetchone()[0],1)
        db.close()

if __name__=='__main__': unittest.main()
