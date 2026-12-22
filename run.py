"""MINTORA backend bootstrap. Never run Flask debug mode in production."""
import os
from pathlib import Path
from dotenv import load_dotenv
load_dotenv(Path(__file__).resolve().parent / '.env')
from mintora.app import create_app
from mintora.db import get_db,init_db,seed_canonical_data
from mintora.pipeline import recover_interrupted,launch_task
from mintora.security import hash_password

if not os.getenv('SECRET_KEY') or len(os.environ['SECRET_KEY']) < 32:
    raise RuntimeError('Set SECRET_KEY to at least 32 random characters in .env')
app=create_app()
with app.app_context():
    init_db(app.config['DATABASE']); db=get_db(app.config['DATABASE'])
    try:
        seed_canonical_data(db)
        admin_email=os.getenv('MINTORA_ADMIN_EMAIL','admin@mintora.local').lower()
        admin_password=os.getenv('MINTORA_ADMIN_PASSWORD','')
        if not admin_password or len(admin_password)<14:
            raise RuntimeError('Set MINTORA_ADMIN_PASSWORD to a unique password of at least 14 characters')
        existing=db.execute('SELECT id FROM users WHERE email=?',(admin_email,)).fetchone()
        if not existing:
            import uuid
            from mintora.app import utc_now
            db.execute('INSERT INTO users(id,email,password_hash,is_active,created_at) VALUES(?,?,?,?,?)',(str(uuid.uuid4()),admin_email,hash_password(admin_password),1,utc_now()))
            db.commit()
    finally: db.close()
    for task_id in recover_interrupted(app.config['DATABASE']): launch_task(task_id,app.config['DATABASE'])
if __name__=='__main__':
    app.run(host=os.getenv('HOST','127.0.0.1'),port=int(os.getenv('PORT','5000')),debug=False)
