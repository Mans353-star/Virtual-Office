import os, tempfile, uuid, unittest
from mintora.db import init_db, get_db, seed_canonical_data
from datetime import datetime, timezone
from mintora.manager import build_manager_plan, critical_action_digest, critical_action_summary
from mintora.whatsapp import create_request, transition, action_digest

def utc_now(): return datetime.now(timezone.utc).isoformat(timespec="seconds")

class Phase2Tests(unittest.TestCase):
 def setUp(self):
  self.tmp=tempfile.TemporaryDirectory(); self.path=os.path.join(self.tmp.name,"db.sqlite")
  init_db(self.path); db=get_db(self.path); seed_canonical_data(db)
  self.uid=str(uuid.uuid4())
  db.execute("INSERT INTO users(id,email,password_hash,is_active,created_at) VALUES(?,?,?,?,?)",
             (self.uid,"phase2@test.local","test-hash",1,utc_now()))
  db.commit(); db.close()
 def tearDown(self): self.tmp.cleanup()
 def test_manager_requires_human_for_financial_and_irreversible(self):
  plan=build_manager_plan("تنفيذ تحويل مالي","تحويل مبلغ إلى مورد")
  self.assertTrue(plan.human_approval_required)
  self.assertEqual(plan.final_action,"await_human_approval")
  self.assertEqual(plan.source,"deterministic_fallback")
 def test_critical_approval_digest_is_task_specific(self):
  a=critical_action_digest("Publish report","External publication")
  b=critical_action_digest("Publish report","Different external publication")
  self.assertNotEqual(a,b)
  self.assertEqual(set(critical_action_summary("x","y")),{"problem","impact","option"})
 def test_manager_fallback_decomposes_task(self):
  plan=build_manager_plan("Build API","Create endpoint and tests")
  self.assertTrue(plan.subtasks); self.assertTrue(plan.office_slug)
 def test_whatsapp_approval_bound_to_exact_action(self):
  rid=create_request(self.path,self.uid,"customer-1","Prepare proposal")
  summary={"problem":"proposal requested","impact":"customer delivery","option":"prepare draft"}
  digest=action_digest("execution",summary)
  with self.assertRaises(ValueError):
   transition(self.path,rid,"customer_approved",self.uid,summary,"bad-digest")
  transition(self.path,rid,"customer_approved",self.uid,summary,digest)
  transition(self.path,rid,"planned",self.uid)
  transition(self.path,rid,"in_progress",self.uid)
  transition(self.path,rid,"result_ready",self.uid)
  final={"problem":"draft ready","impact":"external delivery","option":"send approved draft"}
  transition(self.path,rid,"final_approved",self.uid,final,action_digest("final_send",final))
  transition(self.path,rid,"sent",self.uid)
  db=get_db(self.path); state=db.execute("SELECT state FROM whatsapp_requests WHERE id=?",(rid,)).fetchone()["state"]; db.close()
  self.assertEqual(state,"sent")
 def test_whatsapp_rejection_requires_reason(self):
  rid=create_request(self.path,self.uid,"customer-2","Need a quote")
  summary={"problem":"quote","impact":"work","option":"prepare"}
  transition(self.path,rid,"customer_approved",self.uid,summary,action_digest("execution",summary))
  transition(self.path,rid,"planned",self.uid); transition(self.path,rid,"in_progress",self.uid); transition(self.path,rid,"result_ready",self.uid)
  with self.assertRaises(ValueError):
   transition(self.path,rid,"result_rejected",self.uid,rejection_reason="")
if __name__=="__main__": unittest.main()
