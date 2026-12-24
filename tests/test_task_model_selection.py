import sqlite3

import app as mintora_app


def test_build_chain_contains_only_the_selected_model():
    assert mintora_app.build_chain("gemini", "gemini-3.6-flash") == ["gemini-3.6-flash"]
    assert mintora_app.build_chain("openai", "gpt-4o-mini") == ["gpt-4o-mini"]


def test_every_agent_role_uses_the_same_task_model():
    office = {"provider": "gemini", "model": "gemini-3.8-flash"}
    profile = {"type": "coding", "complexity": "high"}
    for role, _label, _title in mintora_app.AGENT_ROLES:
        provider, models = mintora_app.pick_models(
            role, profile, office, avoid=("gemini-3.8-flash",),
        )
        assert provider == "gemini"
        assert models == ["gemini-3.8-flash"]


def test_task_specific_model_overrides_office_default():
    conn = sqlite3.connect(":memory:")
    conn.row_factory = sqlite3.Row
    office = {"provider": "gemini", "model": "gemini-3.8-flash"}
    mintora_app.set_task_ai_target(conn, 17, "openai", "gpt-4o-mini")
    assert mintora_app.get_task_ai_target(conn, 17, office) == ("openai", "gpt-4o-mini")
    assert mintora_app.get_task_ai_target(conn, 18, office) == ("gemini", "gemini-3.8-flash")
    conn.close()



def test_customer_model_catalog_contains_only_priced_models():
    card = mintora_app.load_rate_card()
    pricing_date = "2026-12-24"
    catalog = mintora_app.model_catalog()
    assert catalog
    for item in catalog:
        result = mintora_app.calculate_usage_pricing(
            provider=item["provider"], model=item["model"],
            input_tokens=1, output_tokens=1,
            occurred_on=pricing_date, rate_card=card,
        )
        assert result["pricing_status"] == "priced"
        assert item["pricing_status"] == "priced"
    assert not any(item["model"] == "gemini-2.5-pro" for item in catalog)
