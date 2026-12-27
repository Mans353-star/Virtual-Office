from supervisor_agent import build_supervisor_prompt


def test_supervisor_prompt_is_independent_final_office_delivery_gate():
    prompt = build_supervisor_prompt("هندسة البرمجيات")
    assert "Supervisor" in prompt
    assert "الموافقات البشرية" in prompt
    assert "الإدارة العامة" in prompt
    assert "اعتمادك هو قرار التسليم النهائي داخل المكتب" in prompt
