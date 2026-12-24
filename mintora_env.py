"""Load the project's local .env file before application modules read settings."""
import os

from dotenv import load_dotenv
from sandbox_runtime import configure_sandbox_environment

PROJECT_DIR = os.path.dirname(os.path.abspath(__file__))
ENV_FILE = os.path.join(PROJECT_DIR, ".env")

# Existing shell/host variables always take precedence over local .env values.
load_dotenv(ENV_FILE, override=False)

# Configure an explicitly opted-in disposable sandbox before any module reads DB paths.
configure_sandbox_environment()
