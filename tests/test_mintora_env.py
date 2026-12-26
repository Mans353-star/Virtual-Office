import os

import pytest

from mintora_env import validate_private_env_file


@pytest.mark.skipif(os.name != "posix", reason="POSIX mode bits are not Windows ACL verification")
def test_private_env_file_requires_owner_only_permissions(tmp_path):
    env_file = tmp_path / ".env"
    env_file.write_text("MINTORA_SESSION_SECRET=placeholder\n", encoding="utf-8")
    env_file.chmod(0o600)
    assert validate_private_env_file(env_file) is None

    env_file.chmod(0o644)
    assert "too broad" in validate_private_env_file(env_file)


def test_missing_env_file_can_use_host_secret_manager_values(tmp_path):
    assert validate_private_env_file(tmp_path / ".env") is None
