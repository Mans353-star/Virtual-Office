"""WhatsApp request lifecycle and action-bound human approvals (transport adapter independent)."""
from __future__ import annotations
import hashlib, json
from .db import get_db
from .pipeline import now

TRANSITIONS = {
 "received": {"customer_approved"},
 "customer_approved": {"planned"},
 "planned": {"in_progress"},
 "in_progress": {"result_ready"},
 "result_ready": {"result_rejected", "final_approved"},
 "result_rejected": {"planned"},
 "final_approved": {"sent"},
 "sent": {"closed"},
 "closed": set(),
}

def action_digest(action: str, summary: dict) -> str:
    canonical=json.dumps({"action":action,"summary":summary},sort_keys=True,ensure_ascii=False,separators=(",",":"))
    return hashlib.sha256(canonical.encode()).hexdigest()

def create_request(db_path: str, owner_id: str, customer_ref: str, request_text: str) -> int:
    if not customer_ref or len(customer_ref)>160 or not request_text.strip() or len(request_text)>20000:
        raise ValueError("invalid_request")
    db=get_db(db_path)
    try:
        cur=db.execute("INSERT INTO whatsapp_requests(owner_id,customer_ref,request_text,state,created_at,updated_at) VALUES(?,?,?,'received',?,?)",
                       (owner_id,customer_ref,request_text,now(),now()))
        db.commit(); return int(cur.lastrowid)
    finally: db.close()

def transition(db_path: str, request_id: int, target: str, actor: str,
               summary: dict | None = None, digest: str | None = None,
               rejection_reason: str | None = None) -> None:
    db=get_db(db_path)
    try:
        db.execute("BEGIN IMMEDIATE")
        row=db.execute("SELECT state FROM whatsapp_requests WHERE id=?",(request_id,)).fetchone()
        if not row: raise LookupError("request_not_found")
        current=row["state"]
        if target not in TRANSITIONS.get(current,set()): raise ValueError("invalid_transition")
        approval_type={"customer_approved":"execution","final_approved":"final_send"}.get(target)
        if approval_type:
            if not isinstance(summary,dict) or not summary: raise ValueError("approval_summary_required")
            expected=action_digest(approval_type,summary)
            if digest != expected: raise ValueError("approval_digest_mismatch")
            db.execute("INSERT INTO whatsapp_approvals(request_id,approval_type,action_digest,summary_json,approved_by,approved_at) VALUES(?,?,?,?,?,?)",
                       (request_id,approval_type,expected,json.dumps(summary,ensure_ascii=False),actor,now()))
        if target=="result_rejected" and (not rejection_reason or not rejection_reason.strip()):
            raise ValueError("rejection_reason_required")
        db.execute("UPDATE whatsapp_requests SET state=?,rejection_reason=?,updated_at=? WHERE id=?",
                   (target,rejection_reason if target=="result_rejected" else None,now(),request_id))
        if target=="sent":
            # The send step must be performed by a separately authorized transport adapter.
            prior=db.execute("SELECT 1 FROM whatsapp_approvals WHERE request_id=? AND approval_type='final_send' ORDER BY id DESC LIMIT 1",(request_id,)).fetchone()
            if not prior: raise ValueError("final_approval_missing")
        if target=="closed":
            db.execute("INSERT INTO post_sale_followups(request_id,followup_type,status,created_at) VALUES(?, 'satisfaction_check','pending',?)",(request_id,now()))
        db.commit()
    except Exception:
        db.rollback(); raise
    finally: db.close()
