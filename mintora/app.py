from __future__ import annotations
import os,re,uuid,json,hashlib,secrets
from datetime import datetime,timezone,timedelta
from pathlib import Path
from flask import Flask,jsonify,request,g,Response
from werkzeug.exceptions import BadRequest
from .db import get_db,init_db,seed_canonical_data
from .pipeline import launch_task
from .security import issue_token,require_auth,rate_limit,hash_password,verify_password,audit
from .crypto import encrypt_text,decrypt_text
from .whatsapp import create_request as create_whatsapp_request, transition as transition_whatsapp_request
from .manager import critical_action_digest, critical_action_summary

BASE_DIR=Path(__file__).resolve().parent.parent

def utc_now(): return datetime.now(timezone.utc).isoformat(timespec='seconds')
def valid_id(value): return bool(re.fullmatch(r'[0-9a-fA-F-]{36}',value or ''))
def estimate_cost(title,description):
    # Conservative planning estimate; actual provider usage is recorded separately after execution.
    tokens=max(1,(len(title)+len(description)+3)//4); out=max(512,min(4096,tokens*2))
    return {'input_tokens':tokens,'output_tokens':out,'estimated_cost_usd':round(tokens*0.000003+out*0.000015,6)}
def owned_task(task_id):
    if not valid_id(task_id): return None
    return g.db.execute('SELECT * FROM tasks WHERE id=? AND owner_id=?',(task_id,g.actor)).fetchone()
def create_app(test_config=None):
    app=Flask(__name__)
    app.config.update(DATABASE=str(Path(os.getenv('MINTORA_DB_PATH',BASE_DIR/'office.db')).resolve()),MAX_CONTENT_LENGTH=1024*1024,
      JSON_SORT_KEYS=False,SECRET_KEY=os.getenv('SECRET_KEY',''),TOKEN_TTL_SECONDS=int(os.getenv('TOKEN_TTL_SECONDS','3600')))
    if test_config: app.config.update(test_config)
    if not app.config['SECRET_KEY'] and not app.testing: raise RuntimeError('SECRET_KEY must be configured; refusing insecure startup')
    allowed_origins = {x.strip() for x in os.getenv('MINTORA_ALLOWED_ORIGINS','').split(',') if x.strip()}
    allowed_methods = {'GET','POST','OPTIONS'}
    allowed_headers = {'authorization','content-type','idempotency-key','x-correlation-id'}
    @app.after_request
    def headers(r):
        r.headers.update({
          'X-Content-Type-Options':'nosniff','X-Frame-Options':'DENY',
          'Referrer-Policy':'no-referrer','Cache-Control':'no-store',
          'Content-Security-Policy':"default-src 'self'; script-src 'self'; object-src 'none'; base-uri 'self'; frame-ancestors 'none'; form-action 'self'; upgrade-insecure-requests",
          'Strict-Transport-Security':'max-age=63072000; includeSubDomains',
          'Permissions-Policy':'camera=(), microphone=(), geolocation=()'
        })
        origin=request.headers.get('Origin')
        if origin and origin in allowed_origins:
            r.headers['Access-Control-Allow-Origin']=origin
            r.headers['Vary']='Origin'
            r.headers['Access-Control-Allow-Methods']='GET, POST, OPTIONS'
            r.headers['Access-Control-Allow-Headers']='Authorization, Content-Type, Idempotency-Key, X-Correlation-ID'
        return r
    @app.before_request
    def connect():
        g.db=get_db(app.config['DATABASE'])
        origin=request.headers.get('Origin')
        if origin and origin not in allowed_origins:
            audit(g.db, 'anonymous', 'cors_origin_rejected', 'Disallowed Origin rejected.', result='blocked')
            g.db.commit()
            return jsonify({'error':'not_found'}),404
        if request.method == 'OPTIONS':
            requested_method=request.headers.get('Access-Control-Request-Method','').upper()
            requested_headers={h.strip().lower() for h in request.headers.get('Access-Control-Request-Headers','').split(',') if h.strip()}
            if not origin or requested_method not in allowed_methods or not requested_headers.issubset(allowed_headers):
                return jsonify({'error':'preflight_rejected'}),403
            return ('',204)
    @app.teardown_appcontext
    def close(_e=None):
        db=g.pop('db',None)
        if db: db.close()
    @app.errorhandler(BadRequest)
    def bad(_e): return jsonify({'error':'bad_request'}),400
    @app.errorhandler(413)
    def large(_e): return jsonify({'error':'payload_too_large'}),413
    @app.get('/health')
    def health():
        row=g.db.execute('SELECT COUNT(*) n FROM offices').fetchone(); return jsonify({'status':'ok','offices':row['n']})
    @app.post('/api/auth/login')
    @rate_limit(8,300)
    def login():
        p=request.get_json(silent=True) or {}; email=p.get('email'); password=p.get('password')
        if not isinstance(email,str) or not isinstance(password,str) or len(password)>1024: return jsonify({'error':'invalid_credentials'}),401
        row=g.db.execute('SELECT id,password_hash,is_active FROM users WHERE email=?',(email.strip().lower(),)).fetchone()
        if not row or not row['is_active'] or not verify_password(row['password_hash'],password):
            audit(g.db,'anonymous','auth_failed','Invalid login attempt'); g.db.commit(); return jsonify({'error':'invalid_credentials'}),401
        audit(g.db,row['id'],'auth_login','Login successful'); g.db.commit()
        return jsonify({'access_token':issue_token(row['id']),'token_type':'Bearer','expires_in':app.config['TOKEN_TTL_SECONDS']})
    @app.post('/api/auth/token')
    @rate_limit(8,300)
    def legacy_login():
        p=request.get_json(silent=True) or {}; password=p.get('password','')
        row=g.db.execute('SELECT id,password_hash FROM users WHERE email=? AND is_active=1',('admin@mintora.local',)).fetchone()
        if not row or not isinstance(password,str) or not verify_password(row['password_hash'],password): return jsonify({'error':'invalid_credentials'}),401
        return jsonify({'access_token':issue_token(row['id']),'token_type':'Bearer','expires_in':app.config['TOKEN_TTL_SECONDS']})
    @app.post('/api/auth/consent')
    @require_auth
    def consent():
        p=request.get_json(silent=True) or {}; action=p.get('action'); accepted=p.get('accepted')
        if not isinstance(action,str) or not re.fullmatch(r'[a-z_]{3,64}',action) or accepted is not True: return jsonify({'error':'explicit_consent_required'}),422
        tid=p.get('task_id');
        if tid and not owned_task(tid): return jsonify({'error':'not_found'}),404
        g.db.execute('INSERT INTO consents(user_id,action,task_id,consented,created_at) VALUES(?,?,?,?,?)',(g.actor,action,tid,1,utc_now()))
        audit(g.db,g.actor,'consent_granted',f'Explicit consent: {action}',tid); g.db.commit(); return jsonify({'accepted':True}),201
    @app.post('/api/trials/activate')
    @require_auth
    def activate_trial():
        p=request.get_json(silent=True) or {}; package=p.get('package_key')
        if not isinstance(package,str) or not re.fullmatch(r'[a-zA-Z0-9._-]{2,64}',package):
            return jsonify({'error':'validation_error','field':'package_key'}),422
        user=g.db.execute('SELECT created_at FROM users WHERE id=?',(g.actor,)).fetchone()
        created=datetime.fromisoformat(user['created_at'].replace('Z','+00:00'))
        if created.tzinfo is None: created=created.replace(tzinfo=timezone.utc)
        now_dt=datetime.now(timezone.utc); deadline=created+timedelta(days=14)
        if now_dt>deadline: return jsonify({'error':'activation_window_expired','deadline_at':deadline.isoformat()}),409
        existing=g.db.execute('SELECT activated_at,expires_at,status FROM package_trials WHERE user_id=? AND package_key=?',(g.actor,package)).fetchone()
        if existing:
            state='expired' if datetime.fromisoformat(existing['expires_at'].replace('Z','+00:00')) <= now_dt else existing['status']
            if state=='expired' and existing['status']!='expired':
                g.db.execute('UPDATE package_trials SET status=\'expired\' WHERE user_id=? AND package_key=?',(g.actor,package)); g.db.commit()
            return jsonify({'package_key':package,'activated_at':existing['activated_at'],'expires_at':existing['expires_at'],'status':state,'already_activated':True}),200
        activated=now_dt.isoformat(timespec='seconds'); expires=(now_dt+timedelta(days=7)).isoformat(timespec='seconds')
        g.db.execute('INSERT INTO package_trials(user_id,package_key,activated_at,expires_at,account_deadline_at,status) VALUES(?,?,?,?,?,?)',(g.actor,package,activated,expires,deadline.isoformat(timespec='seconds'),'active'))
        g.db.execute('INSERT INTO conversion_events(user_id,package_key,event_name,source,metadata_json,created_at) VALUES(?,?,?,?,?,?)',(g.actor,package,'trial_activated','app','{}',activated))
        audit(g.db,g.actor,'trial_activated','Seven-day package trial activated.',result='success');g.db.commit()
        return jsonify({'package_key':package,'activated_at':activated,'expires_at':expires,'status':'active','duration_days':7}),201

    @app.get('/api/trials')
    @require_auth
    def list_trials():
        g.db.execute("UPDATE package_trials SET status='expired' WHERE user_id=? AND status='active' AND expires_at<=?",(g.actor,utc_now())); g.db.commit()
        rows=g.db.execute('SELECT package_key,activated_at,expires_at,account_deadline_at,status FROM package_trials WHERE user_id=? ORDER BY id DESC',(g.actor,)).fetchall()
        return jsonify({'items':[dict(x) for x in rows]})

    @app.post('/api/conversions/events')
    @require_auth
    def conversion_event():
        p=request.get_json(silent=True) or {}; package=p.get('package_key'); event=p.get('event_name'); source=p.get('source','app')
        allowed={'trial_viewed','trial_activated','trial_expired','purchase_started','purchase_completed','purchase_cancelled'}
        if not isinstance(package,str) or not re.fullmatch(r'[a-zA-Z0-9._-]{2,64}',package) or event not in allowed or not isinstance(source,str) or len(source)>64:
            return jsonify({'error':'validation_error'}),422
        metadata=p.get('metadata',{})
        if not isinstance(metadata,dict): return jsonify({'error':'validation_error','field':'metadata'}),422
        # Store bounded, non-secret event metadata only; never accept credentials or raw request bodies.
        safe=json.dumps(metadata,ensure_ascii=False)[:2000]
        g.db.execute('INSERT INTO conversion_events(user_id,package_key,event_name,source,metadata_json,created_at) VALUES(?,?,?,?,?,?)',(g.actor,package,event,source,safe,utc_now()))
        g.db.commit(); return jsonify({'recorded':True}),201

    @app.get('/api/conversions/events')
    @require_auth
    def list_conversion_events():
        rows=g.db.execute('SELECT package_key,event_name,source,metadata_json,created_at FROM conversion_events WHERE user_id=? ORDER BY id DESC LIMIT 200',(g.actor,)).fetchall()
        return jsonify({'items':[dict(x) for x in rows]})

    @app.post('/api/whatsapp/requests')
    @require_auth
    @rate_limit(20,60)
    def whatsapp_request_create():
        p=request.get_json(silent=True) or {}
        customer_ref=p.get('customer_ref'); request_text=p.get('request_text')
        if not isinstance(customer_ref,str) or not isinstance(request_text,str):
            return jsonify({'error':'validation_error'}),422
        try:
            rid=create_whatsapp_request(app.config['DATABASE'],g.actor,customer_ref,request_text)
        except ValueError:
            return jsonify({'error':'validation_error'}),422
        audit(g.db,g.actor,'whatsapp_request_received',f'WhatsApp request {rid} received.');g.db.commit()
        return jsonify({'request_id':rid,'state':'received'}),201

    @app.get('/api/whatsapp/requests/<int:request_id>')
    @require_auth
    def whatsapp_request_detail(request_id):
        row=g.db.execute('SELECT id,customer_ref,request_text,state,rejection_reason,created_at,updated_at FROM whatsapp_requests WHERE id=? AND owner_id=?',(request_id,g.actor)).fetchone()
        if not row:return jsonify({'error':'not_found'}),404
        return jsonify(dict(row))

    @app.post('/api/whatsapp/requests/<int:request_id>/transition')
    @require_auth
    @rate_limit(30,60)
    def whatsapp_request_transition(request_id):
        p=request.get_json(silent=True) or {}; target=p.get('target')
        if not isinstance(target,str):return jsonify({'error':'validation_error'}),422
        if target in {'sent','closed'}:return jsonify({'error':'transport_adapter_required'}),409
        exists=g.db.execute('SELECT id FROM whatsapp_requests WHERE id=? AND owner_id=?',(request_id,g.actor)).fetchone()
        if not exists:return jsonify({'error':'not_found'}),404
        try:
            transition_whatsapp_request(app.config['DATABASE'],request_id,target,g.actor,
                summary=p.get('summary'),digest=p.get('digest'),rejection_reason=p.get('rejection_reason'))
        except LookupError:return jsonify({'error':'not_found'}),404
        except ValueError as exc:return jsonify({'error':str(exc)}),409
        audit(g.db,g.actor,'whatsapp_state_changed',f'Request {request_id} transitioned to {target}.');g.db.commit()
        return jsonify({'request_id':request_id,'state':target}),200

    @app.get('/api/offices')
    @require_auth
    def offices():
        rows=g.db.execute('SELECT o.id,o.slug,o.name_ar,o.name_en,o.complexity,COUNT(a.id) agent_count FROM offices o LEFT JOIN agents a ON a.office_id=o.id GROUP BY o.id ORDER BY o.sort_order').fetchall()
        return jsonify({'items':[dict(x) for x in rows],'count':len(rows)})
    @app.get('/api/offices/<slug>')
    @require_auth
    def office(slug):
        o=g.db.execute('SELECT * FROM offices WHERE slug=?',(slug,)).fetchone()
        if not o:return jsonify({'error':'not_found'}),404
        d=dict(o);d['agents']=[dict(x) for x in g.db.execute('SELECT id,role_key,name_ar,name_en,sequence_no,description FROM agents WHERE office_id=? ORDER BY sequence_no',(o['id'],))]
        return jsonify(d)
    @app.get('/api/agents')
    @require_auth
    def agents():
        slug=request.args.get('office'); q='SELECT a.id,a.role_key,a.name_ar,a.name_en,a.sequence_no,a.description,o.slug office_slug,o.name_ar office_name_ar FROM agents a JOIN offices o ON o.id=a.office_id'; args=()
        if slug:q+=' WHERE o.slug=?';args=(slug,)
        q+=' ORDER BY o.sort_order,a.sequence_no'; rows=g.db.execute(q,args).fetchall();return jsonify({'items':[dict(x) for x in rows],'count':len(rows)})
    @app.post('/api/tasks/estimate')
    @require_auth
    @rate_limit(30,60)
    def estimate():
        p=request.get_json(silent=True) or {}; t=p.get('title',''); d=p.get('description','')
        if not isinstance(t,str) or not isinstance(d,str) or len(t)>160 or len(d)>20000:return jsonify({'error':'validation_error'}),422
        return jsonify(estimate_cost(t,d))
    @app.post('/api/tasks')
    @require_auth
    @rate_limit(10,60)
    def create_task():
        p=request.get_json(silent=True)
        if not isinstance(p,dict):return jsonify({'error':'invalid_json_object'}),400
        title=p.get('title');desc=p.get('description','');slug=p.get('office_slug');key=request.headers.get('Idempotency-Key','')
        if not isinstance(title,str) or not 1<=len(title.strip())<=160 or not isinstance(desc,str) or len(desc)>20000:return jsonify({'error':'validation_error'}),422
        if slug is not None and not isinstance(slug,str):return jsonify({'error':'validation_error'}),422
        if not re.fullmatch(r'[A-Za-z0-9._:-]{8,128}',key):return jsonify({'error':'idempotency_key_required'}),400
        consent=g.db.execute("SELECT 1 FROM consents WHERE user_id=? AND action='submit_task' AND consented=1 ORDER BY id DESC LIMIT 1",(g.actor,)).fetchone()
        if not consent:return jsonify({'error':'consent_required','action':'submit_task'}),403
        raw=json.dumps({'title':title.strip(),'description':desc.strip(),'office_slug':slug},sort_keys=True); digest=hashlib.sha256(raw.encode()).hexdigest()
        prev=g.db.execute('SELECT request_hash,response_json FROM idempotency_keys WHERE user_id=? AND idem_key=?',(g.actor,key)).fetchone()
        if prev:
            if prev['request_hash']!=digest:return jsonify({'error':'idempotency_conflict'}),409
            return jsonify(json.loads(prev['response_json'])),202
        oid=None
        if slug:
            o=g.db.execute('SELECT id FROM offices WHERE slug=?',(slug,)).fetchone()
            if not o:return jsonify({'error':'unknown_office'}),422
            oid=o['id']
        est=estimate_cost(title,desc); tid=str(uuid.uuid4());now=utc_now()
        try:
            g.db.execute('BEGIN IMMEDIATE')
            g.db.execute('INSERT INTO tasks(id,title,description,office_id,status,current_step,created_at,updated_at,owner_id) VALUES(?,?,?,?,?,?,?,?,?)',(tid,encrypt_text(title.strip()),encrypt_text(desc.strip()),oid,'queued',0,now,now,g.actor))
            g.db.execute('INSERT INTO usage_ledger(user_id,task_id,kind,estimated_input_tokens,estimated_output_tokens,estimated_cost_usd,status,created_at) VALUES(?,?,?,?,?,?,?,?)',(g.actor,tid,'reservation',est['input_tokens'],est['output_tokens'],est['estimated_cost_usd'],'reserved',now))
            response={'task_id':tid,'status':'queued','created_at':now,'estimate':est}
            g.db.execute('INSERT INTO idempotency_keys(user_id,idem_key,request_hash,response_json,created_at) VALUES(?,?,?,?,?)',(g.actor,key,digest,json.dumps(response),now))
            audit(g.db,g.actor,'task_created','Task accepted with atomic estimated usage reservation.',tid);g.db.commit()
        except Exception:
            g.db.rollback();raise
        launch_task(tid,app.config['DATABASE']);return jsonify(response),202
    @app.post('/api/tasks/<task_id>/approve-action')
    @require_auth
    @rate_limit(10,60)
    def approve_critical_task_action(task_id):
        task=owned_task(task_id)
        if not task:return jsonify({'error':'not_found'}),404
        if task['status']!='awaiting_approval':return jsonify({'error':'task_not_awaiting_approval'}),409
        title=decrypt_text(task['title']); description=decrypt_text(task['description'])
        expected_summary=critical_action_summary(title,description)
        p=request.get_json(silent=True) or {}
        if p.get('summary')!=expected_summary:return jsonify({'error':'approval_summary_mismatch','required_summary':expected_summary}),422
        expected_digest=critical_action_digest(title,description)
        if p.get('digest')!=expected_digest:return jsonify({'error':'approval_digest_mismatch'}),422
        g.db.execute('INSERT OR IGNORE INTO task_action_approvals(task_id,action_digest,summary_json,approved_by,approved_at) VALUES(?,?,?,?,?)',
            (task_id,expected_digest,json.dumps(expected_summary,ensure_ascii=False),g.actor,utc_now()))
        g.db.execute("UPDATE tasks SET status='queued',updated_at=? WHERE id=?",(utc_now(),task_id))
        audit(g.db,g.actor,'critical_action_approved','Exact task-bound critical action approved.',task_id);g.db.commit()
        launch_task(task_id,app.config['DATABASE'])
        return jsonify({'approved':True,'task_id':task_id,'status':'queued'}),202

    @app.get('/api/tasks')
    @require_auth
    def tasks():
        try: limit=max(1,min(100,int(request.args.get('limit','30')))); offset=max(0,int(request.args.get('offset','0')))
        except ValueError:return jsonify({'error':'invalid_pagination'}),422
        rows=g.db.execute('SELECT t.id,t.title,t.status,t.current_step,t.created_at,t.updated_at,o.slug office_slug,o.name_ar office_name_ar FROM tasks t LEFT JOIN offices o ON o.id=t.office_id WHERE t.owner_id=? ORDER BY t.created_at DESC LIMIT ? OFFSET ?',(g.actor,limit,offset)).fetchall()
        items=[dict(x) for x in rows]; [x.update(title=decrypt_text(x['title'])) for x in items]; return jsonify({'items':items,'count':len(items),'limit':limit,'offset':offset})
    @app.get('/api/tasks/<task_id>')
    @require_auth
    def task_detail(task_id):
        task=owned_task(task_id)
        if not task:return jsonify({'error':'not_found'}),404
        d=dict(task);d['title']=decrypt_text(d['title']);d['description']=decrypt_text(d['description']);d['logs']=[dict(x) for x in g.db.execute('SELECT actor,event_type,message,created_at FROM task_log WHERE task_id=? ORDER BY id',(task_id,))];d['steps']=[dict(x) for x in g.db.execute('SELECT step_no,agent_role,status,input_summary,output_summary,started_at,completed_at FROM pipeline_steps WHERE task_id=? ORDER BY step_no',(task_id,))]; [x.update(output_summary=decrypt_text(x['output_summary'])) for x in d['steps']]
        return jsonify(d)
    @app.post('/api/tasks/<task_id>/feedback/reject')
    @require_auth
    @rate_limit(10,60)
    def reject_task_result(task_id):
        task=owned_task(task_id)
        if not task:return jsonify({'error':'not_found'}),404
        if task['status'] not in ('done','quality_rejected'):
            return jsonify({'error':'task_result_not_ready'}),409
        p=request.get_json(silent=True) or {}
        reason=p.get('reason',''); category=p.get('category','general'); lesson=p.get('lesson',''); prevention=p.get('prevention','')
        if not all(isinstance(x,str) for x in (reason,category,lesson,prevention)) or not reason.strip() or len(reason)>3000 or len(category)>80 or len(lesson)>3000 or len(prevention)>3000:
            return jsonify({'error':'validation_error'}),422
        root_cause=p.get('root_cause','')
        if not isinstance(root_cause,str) or len(root_cause)>3000:
            return jsonify({'error':'validation_error'}),422
        if not lesson.strip() or not root_cause.strip():
            return jsonify({'error':'root_cause_and_lesson_required'}),422
        now=utc_now()
        g.db.execute("INSERT INTO evaluation_events(task_id,event_type,reason,root_cause,created_at) VALUES(?,?,?,?,?)",
                     (task_id,'human_reject',encrypt_text(reason.strip()),encrypt_text(root_cause.strip()),now))
        g.db.execute("INSERT INTO institutional_lessons(task_id,source_event,category,lesson,prevention,created_at) VALUES(?,?,?,?,?,?)",
                     (task_id,'human_reject',category.strip() or 'general',encrypt_text(lesson.strip()),encrypt_text(prevention.strip()),now))
        g.db.execute("UPDATE tasks SET status='rejected_by_user',updated_at=? WHERE id=?",(now,task_id))
        audit(g.db,g.actor,'task_result_rejected','Human rejection and root-cause lesson recorded; content encrypted.',task_id)
        g.db.commit()
        return jsonify({'recorded':True,'task_id':task_id,'status':'rejected_by_user'}),201

    @app.get('/api/tasks/<task_id>/evaluation')
    @require_auth
    def task_evaluation(task_id):
        if not owned_task(task_id):return jsonify({'error':'not_found'}),404
        events=g.db.execute('SELECT id,event_type,score,min_score,reason,root_cause,created_at FROM evaluation_events WHERE task_id=? ORDER BY id',(task_id,)).fetchall()
        lessons=g.db.execute('SELECT id,source_event,category,lesson,prevention,created_at FROM institutional_lessons WHERE task_id=? ORDER BY id',(task_id,)).fetchall()
        out=[]
        for row in events:
            item=dict(row);item['reason']=decrypt_text(item['reason']);item['root_cause']=decrypt_text(item['root_cause']);out.append(item)
        learned=[]
        for row in lessons:
            item=dict(row);item['lesson']=decrypt_text(item['lesson']);item['prevention']=decrypt_text(item['prevention']);learned.append(item)
        return jsonify({'events':out,'lessons':learned})

    @app.get('/api/tasks/<task_id>/report/view')
    @require_auth
    def report_view(task_id):
        if not owned_task(task_id):return jsonify({'error':'not_found'}),404
        row=g.db.execute("SELECT title,details,mime_type,created_at FROM escalations_reports WHERE task_id=? AND record_type='report' ORDER BY id DESC LIMIT 1",(task_id,)).fetchone()
        if not row:return jsonify({'error':'report_not_ready'}),409
        audit(g.db,g.actor,'report_view','Report viewed.',task_id);g.db.commit();report=dict(row);report['title']=decrypt_text(report['title']);report['details']=decrypt_text(report['details']);return jsonify(report)
    @app.get('/api/tasks/<task_id>/report/download')
    @require_auth
    def report_download(task_id):
        if not owned_task(task_id):return jsonify({'error':'not_found'}),404
        row=g.db.execute("SELECT title,details FROM escalations_reports WHERE task_id=? AND record_type='report' ORDER BY id DESC LIMIT 1",(task_id,)).fetchone()
        if not row:return jsonify({'error':'report_not_ready'}),409
        name=re.sub(r'[^A-Za-z0-9_-]+','_',decrypt_text(row['title'])).strip('_')[:80] or 'mintora-report'
        audit(g.db,g.actor,'report_download','Report downloaded.',task_id);g.db.commit()
        return Response(decrypt_text(row['details']),mimetype='text/markdown; charset=utf-8',headers={'Content-Disposition':f'attachment; filename="{name}.md"'})
    @app.get('/api/tasks/<task_id>/logs')
    @require_auth
    def logs(task_id):
        if not owned_task(task_id):return jsonify({'error':'not_found'}),404
        rows=g.db.execute('SELECT actor,event_type,message,created_at FROM task_log WHERE task_id=? ORDER BY id',(task_id,)).fetchall();return jsonify({'items':[dict(x) for x in rows]})
    @app.get('/api/usage')
    @require_auth
    def usage():
        rows=g.db.execute('SELECT task_id,estimated_input_tokens,estimated_output_tokens,actual_input_tokens,actual_output_tokens,estimated_cost_usd,actual_cost_usd,status,created_at FROM usage_ledger WHERE user_id=? ORDER BY id DESC LIMIT 100',(g.actor,)).fetchall();return jsonify({'items':[dict(x) for x in rows]})
    return app

app = None  # Application is created by run.py after environment validation.
