"""Server-side authentication, authorization, throttling and audit primitives."""
from __future__ import annotations
import os, time, threading, secrets, json, uuid
from collections import defaultdict, deque
from functools import wraps
from flask import request, jsonify, current_app, g
from itsdangerous import URLSafeTimedSerializer, BadSignature, SignatureExpired
from argon2 import PasswordHasher
from argon2.exceptions import VerifyMismatchError, VerificationError

_hasher = PasswordHasher(time_cost=3, memory_cost=65536, parallelism=2)
_buckets = defaultdict(deque); _lock = threading.Lock()

def hash_password(password: str) -> str: return _hasher.hash(password)
def verify_password(encoded: str, password: str) -> bool:
    try: return _hasher.verify(encoded, password)
    except (VerifyMismatchError, VerificationError, ValueError): return False

def issue_token(subject: str) -> str:
    return URLSafeTimedSerializer(current_app.config['SECRET_KEY'], salt='mintora-auth-v2').dumps({'sub':subject,'jti':secrets.token_urlsafe(18)})
def verify_token(token: str, max_age: int = 3600) -> str | None:
    try:
        claims=URLSafeTimedSerializer(current_app.config['SECRET_KEY'],salt='mintora-auth-v2').loads(token,max_age=max_age)
        return claims.get('sub')
    except (BadSignature, SignatureExpired, AttributeError): return None

def rate_limit(limit: int = 30, window: int = 60):
    def decorate(fn):
        @wraps(fn)
        def wrapped(*args, **kwargs):
            key=(request.remote_addr or 'unknown',request.endpoint or fn.__name__); now=time.monotonic()
            with _lock:
                q=_buckets[key]
                while q and q[0] <= now-window: q.popleft()
                if len(q)>=limit:
                    try:
                        audit(g.db, getattr(g, 'actor', 'anonymous'), 'rate_limit_exceeded',
                              'Request throttled.', result='blocked',
                              metadata={'endpoint': request.endpoint or fn.__name__})
                        g.db.commit()
                    except Exception:
                        g.db.rollback()
                    return jsonify({'error':'rate_limited','retry_after_seconds':max(1,int(window-(now-q[0])))}),429
                q.append(now)
            return fn(*args,**kwargs)
        return wrapped
    return decorate

def require_auth(fn):
    @wraps(fn)
    def wrapped(*args, **kwargs):
        header=request.headers.get('Authorization',''); token=header[7:] if header.startswith('Bearer ') else ''
        subject=verify_token(token,int(current_app.config.get('TOKEN_TTL_SECONDS',3600)))
        if not subject: return jsonify({'error':'unauthorized'}),401
        row=g.db.execute('SELECT id,email,is_active FROM users WHERE id=?',(subject,)).fetchone()
        if not row or not row['is_active']: return jsonify({'error':'unauthorized'}),401
        g.actor=row['id']; g.actor_email=row['email']
        return fn(*args,**kwargs)
    return wrapped

def audit(db, actor, event, message, task_id=None, result='success', metadata=None):
    from datetime import datetime, timezone
    now = datetime.now(timezone.utc).isoformat(timespec='seconds')
    correlation_id = request.headers.get('X-Correlation-ID') or str(uuid.uuid4())
    # Never store bearer tokens, passwords, API keys, or request bodies in audit metadata.
    safe_metadata = metadata if isinstance(metadata, dict) else {}
    db.execute(
      '''INSERT INTO security_audit_events
         (occurred_at,actor,action,target,result,correlation_id,source_ip,metadata_json)
         VALUES(?,?,?,?,?,?,?,?)''',
      (now, str(actor)[:128], str(event)[:128], str(task_id)[:128] if task_id else None,
       str(result)[:32], correlation_id[:128], request.remote_addr,
       json.dumps(safe_metadata, ensure_ascii=False, separators=(',',':'))[:4000]))
    if task_id:
        db.execute('INSERT INTO task_log(task_id,actor,event_type,message,created_at) VALUES(?,?,?,?,?)',
          (task_id,actor,event,str(message)[:1000],now))
