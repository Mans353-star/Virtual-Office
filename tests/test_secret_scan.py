from secret_scan import scan_content


def test_secret_scanner_detects_common_provider_and_cloud_credentials():
    candidate = "AIza" + "A" * 35
    assert "Google API key" in scan_content("app.py", candidate)
    assert "OpenAI-style API key" in scan_content("app.py", "sk-" + "a" * 28)
    assert "AWS access key" in scan_content("app.py", "AKIA" + "A" * 16)


def test_secret_scanner_rejects_private_env_files_and_workflow_secret_references():
    assert "tracked private environment file" in scan_content(".env", "EMPTY=1")
    assert "tracked private environment file" in scan_content(".env.production", "EMPTY=1")
    assert "GitHub Actions secret reference" in scan_content(
        ".github/workflows/ci.yml", "TOKEN: ${{ secrets.DEPLOY_TOKEN }}"
    )


def test_secret_scanner_allows_empty_committed_environment_templates():
    assert scan_content(".env.example", "GEMINI_API_KEY=\n") == []
    assert scan_content(".env.staging.example", "OMNIROUTE_API_KEY=\n") == []
