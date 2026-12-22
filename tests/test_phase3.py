import os,tempfile,uuid,unittest
from mintora.db import init_db,get_db,seed_canonical_data
from mintora.app import create_app,utc_now
from mintora.security import hash_password

class Phase3Tests(unittest.TestCase):
 def setUp(self):
  self.tmp=tempfile.TemporaryDirectory(); self.db=os.path.join(self.tmp.name,'db.sqlite')
  os.environ['SECRET_KEY']='test-secret-key-that-is-long-enough-123456';os.environ['MINTORA_DATA_KEY']='test-data-key-32-byte-secret-value'
  init_db(self.db);d=get_db(self.db);seed_canonical_data(d)
  self.uid=str(uuid.uuid4());d.execute('INSERT INTO users(id,email,password_hash,is_active,created_at) VALUES(?,?,?,?,?)',(self.uid,'a@test.local',hash_password('Correct-Horse-Battery-99'),1,utc_now()));d.commit();d.close()
  self.app=create_app({'TESTING':True,'DATABASE':self.db,'SECRET_KEY':os.environ['SECRET_KEY']});self.c=self.app.test_client()
  r=self.c.post('/api/auth/login',json={'email':'a@test.local','password':'Correct-Horse-Battery-99'});self.assertEqual(r.status_code,200);self.h={'Authorization':'Bearer '+r.json['access_token']}
 def tearDown(self): self.tmp.cleanup()
 def test_offices_and_agents_canonical(self):
  r=self.c.get('/api/offices',headers=self.h);self.assertEqual(r.status_code,200);self.assertEqual(r.json['count'],14);self.assertEqual(sum(x['agent_count'] for x in r.json['items']),98)
 def test_auth_required(self): self.assertEqual(self.c.get('/api/offices').status_code,401)
 def test_consent_required_and_idempotency(self):
  p={'title':'Build an API','description':'Create Flask code'}
  self.assertEqual(self.c.post('/api/tasks',json=p,headers={**self.h,'Idempotency-Key':'abcdefgh1234'}).status_code,403)
  self.assertEqual(self.c.post('/api/auth/consent',json={'action':'submit_task','accepted':True},headers=self.h).status_code,201)
  r=self.c.post('/api/tasks',json=p,headers={**self.h,'Idempotency-Key':'abcdefgh1234'});self.assertEqual(r.status_code,202)
  r2=self.c.post('/api/tasks',json=p,headers={**self.h,'Idempotency-Key':'abcdefgh1234'});self.assertEqual(r2.json['task_id'],r.json['task_id'])
 def test_security_headers(self):
  r=self.c.get('/health');self.assertEqual(r.headers['X-Content-Type-Options'],'nosniff');self.assertEqual(r.headers['X-Frame-Options'],'DENY');self.assertIn('Strict-Transport-Security',r.headers);self.assertIn('Content-Security-Policy',r.headers)
 def test_user_isolation(self):
  self.c.post('/api/auth/consent',json={'action':'submit_task','accepted':True},headers=self.h)
  r=self.c.post('/api/tasks',json={'title':'Private task','description':'secret'},headers={**self.h,'Idempotency-Key':'isolated-key-1234'});tid=r.json['task_id']
  d=get_db(self.db);other=str(uuid.uuid4());d.execute('INSERT INTO users(id,email,password_hash,is_active,created_at) VALUES(?,?,?,?,?)',(other,'b@test.local',hash_password('Another-Password-99'),1,utc_now()));d.commit();d.close()
  from mintora.security import issue_token
  with self.app.app_context(): token=issue_token(other)
  self.assertEqual(self.c.get('/api/tasks/'+tid,headers={'Authorization':'Bearer '+token}).status_code,404)
 def test_field_encryption(self):
  self.c.post('/api/auth/consent',json={'action':'submit_task','accepted':True},headers=self.h)
  r=self.c.post('/api/tasks',json={'title':'Private title','description':'Private body'},headers={**self.h,'Idempotency-Key':'encrypt-key-12345'});d=get_db(self.db);row=d.execute('SELECT title,description FROM tasks WHERE id=?',(r.json['task_id'],)).fetchone();d.close()
  self.assertTrue(row['title'].startswith('enc:v1:'));self.assertNotIn('Private title',row['title'])


 def test_append_only_security_audit(self):
  d=get_db(self.db)
  row=d.execute("SELECT action,actor,correlation_id FROM security_audit_events WHERE action='auth_login' ORDER BY id DESC LIMIT 1").fetchone()
  self.assertIsNotNone(row);self.assertEqual(row['actor'],self.uid);self.assertTrue(row['correlation_id'])
  with self.assertRaises(Exception): d.execute("UPDATE security_audit_events SET action='tampered' WHERE action='auth_login'")
  with self.assertRaises(Exception): d.execute("DELETE FROM security_audit_events WHERE action='auth_login'")
  d.close()
 def test_disallowed_origin_rejected(self):
  r=self.c.get('/health',headers={'Origin':'https://attacker.invalid'})
  self.assertEqual(r.status_code,403)
  self.assertNotIn('Access-Control-Allow-Origin',r.headers)

if __name__=='__main__':unittest.main()

