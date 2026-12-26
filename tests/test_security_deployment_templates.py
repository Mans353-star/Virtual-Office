from pathlib import Path


ROOT = Path(__file__).resolve().parents[1]


def test_nginx_template_enforces_single_hop_forwarding_and_https():
    config = (ROOT / "deploy/nginx-mintora.conf.example").read_text(encoding="utf-8")
    assert "ssl_protocols TLSv1.2 TLSv1.3;" in config
    assert "return 301 https://$host$request_uri;" in config
    assert "proxy_pass http://127.0.0.1:8000;" in config
    assert "proxy_set_header X-Forwarded-For $remote_addr;" in config
    assert "proxy_set_header X-Forwarded-Proto $scheme;" in config
    assert 'add_header Strict-Transport-Security "max-age=31536000" always;' in config
    assert "proxy_set_header X-Forwarded-For $proxy_add_x_forwarded_for;" not in config


def test_daily_backup_timer_is_persistent_and_service_is_hardened():
    timer = (ROOT / "deploy/mintora-backup.timer").read_text(encoding="utf-8")
    service = (ROOT / "deploy/mintora-backup.service").read_text(encoding="utf-8")
    assert "OnCalendar=*-*-* 02:15:00 UTC" in timer
    assert "Persistent=true" in timer
    assert "ExecStart=/opt/mintora/venv/bin/python -m mintora_backup backup --all" in service
    for directive in (
        "NoNewPrivileges=true",
        "PrivateTmp=true",
        "ProtectSystem=full",
        "ProtectHome=true",
        "ProtectKernelTunables=true",
        "ProtectKernelModules=true",
        "ProtectControlGroups=true",
        "RestrictSUIDSGID=true",
        "UMask=0077",
    ):
        assert directive in service


def test_security_runbook_marks_offsite_and_restore_drill_as_open_operational_gates():
    runbook = (ROOT / "SECURITY_OPERATIONS_RUNBOOK_AR.md").read_text(encoding="utf-8")
    assert "لم يتم ربط النسخ بمخزن Off-site" in runbook
    assert "لم تُنفّذ استعادة فعلية من خادم إنتاج" in runbook
    assert "MINTORA_TRUSTED_PROXY_HOPS" in runbook
    assert "قواعد البيانات الحية ليست مشفرة" in runbook
    assert "MINTORA_GMAIL_TOKEN_ENCRYPTION_KEY_NEXT" in runbook
