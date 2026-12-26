"""Load the project's local .env file before application modules read settings."""
import os
from pathlib import Path
import stat

from dotenv import load_dotenv
from sandbox_runtime import configure_sandbox_environment

PROJECT_DIR = os.path.dirname(os.path.abspath(__file__))
ENV_FILE = os.path.join(PROJECT_DIR, ".env")


def validate_private_env_file(path: str | Path) -> str | None:
    """Require owner-only permissions for a local env file on POSIX hosts."""
    env_path = Path(path)
    if not env_path.is_file() or os.name != "posix":
        return None
    mode = stat.S_IMODE(env_path.stat().st_mode)
    if mode & 0o077:
        return "Private .env permissions are too broad; restrict access to the file owner only."
    return None


_env_permission_error = validate_private_env_file(ENV_FILE)
if _env_permission_error:
    raise RuntimeError(_env_permission_error)

# Existing shell/host variables always take precedence over local .env values.
load_dotenv(ENV_FILE, override=False)

# Staging is fail-closed: validate secrets, disabled integrations, and every data path
# before app.py or any database module can initialize a store.
if os.environ.get("MINTORA_ENV", "").strip().lower() == "staging":
    from env_check import validate_environment

    staging_errors, _staging_warnings, _staging_providers = validate_environment(
        dict(os.environ), Path(PROJECT_DIR)
    )
    if staging_errors:
        raise RuntimeError("Staging preflight failed: " + "; ".join(staging_errors))

# Configure an explicitly opted-in disposable sandbox before any module reads DB paths.
configure_sandbox_environment()
