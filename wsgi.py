"""WSGI entry point for production servers such as Gunicorn or Waitress.

Set MINTORA_* environment variables before importing this module.
The runtime initializer is safe to run from multiple workers: schema changes are
serialized in SQLite and only expired task leases are recovered.
"""
from app import app, initialize_runtime

initialize_runtime()
