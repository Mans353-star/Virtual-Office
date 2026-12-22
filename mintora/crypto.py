"""Authenticated field encryption for sensitive user content (Fernet/AES-128-CBC + HMAC-SHA256).
Production deployments should set a dedicated MINTORA_DATA_KEY and manage rotation in a KMS.
"""
import os,base64,hashlib
from cryptography.fernet import Fernet,InvalidToken

def _fernet():
    raw=os.getenv('MINTORA_DATA_KEY') or os.getenv('SECRET_KEY','')
    if not raw: raise RuntimeError('MINTORA_DATA_KEY or SECRET_KEY is required for data encryption')
    key=base64.urlsafe_b64encode(hashlib.sha256(raw.encode()).digest())
    return Fernet(key)
def encrypt_text(value: str) -> str: return 'enc:v1:'+_fernet().encrypt(value.encode()).decode()
def decrypt_text(value: str) -> str:
    if not isinstance(value,str) or not value.startswith('enc:v1:'): return value or ''
    try:return _fernet().decrypt(value[7:].encode()).decode()
    except InvalidToken: raise RuntimeError('Encrypted record authentication failed; check MINTORA_DATA_KEY')
